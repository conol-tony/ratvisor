#!/usr/bin/env bash
# Negative controls, all at once: runs each mutant of the list at the end of this file through
# tools/mutate.sh. A mutant is a small, realistic bug in one crate's code: a check removed or
# weakened, a wrong constant, bit, bound or field, a branch inverted, an error path that goes on,
# a missing step. The proof of its crate should refuse it; one that survives marks a place that
# nothing proved depends on.
#
# usage: mutants.sh [--check] [NAME...]      (default: every mutant of the list)
#
# Prints one line per mutant, then how many were killed, how many survived as the list expects
# (by the kind of reason), how many survived that the list expects to be killed, how many were
# killed that the list expects to survive, and how many could not be tried, each with its names.
# The killed ones are counted by what refused them:
#
#   an open goal: the code no longer meets a contract, as far as the tactics can tell;
#   a failed proof: no goal is open, but a written proof (in proofs/ or specs/) no longer goes
#       through, as something that it proves does not follow any more;
#   only names: all that failed is that a written proof names a fact, a field or a goal that the
#       changed code does not have. That is not evidence that the bug is seen: a proof written for
#       the changed code might pass. These are listed, and the mutant should be written so that
#       the code keeps its shape.
#
# --check proves nothing: it reads the list back, shows each mutant as read, and checks that its
# OLD occurs exactly once in its crate's src/lib.rt.
#
# Each trial proves only the mutant's own crate, against the proved crates below it, so run
# tools/prove.sh first; a change that only a crate above would catch survives here. The copy and
# the log of a mutant stay in build/mutants/NAME and build/mutants/NAME.log.
#
# Exit status: 0 if every mutant was killed or survived as the list expects; 1 if the list is
# wrong about a mutant: one survived that the list expects to be killed, or one marked "~" was
# killed (a line at the end says so); 2 if the list cannot be read or a mutant could not be tried
# (its OLD is not there exactly once, it does not compile, or its trial failed with neither an
# open goal nor a failed proof).
#
# The list: one mutant per line, as
#
#     CRATE ¦ NAME ¦ OLD ¦ NEW
#
# with " ¦ " between the fields (a space, the broken bar U+00A6, a space), which no source holds.
# OLD and NEW are taken exactly as written, blanks included, but for ⏎ (U+23CE), which stands for
# a line break. NEW may be empty: the line then ends in " ¦", with or without the blank after it.
# Each mutant has a comment right above it, of one or more lines that start with "#", which says
# what bug it stands for. Other lines that start with "#", and blank lines, are skipped.
#
# A line that starts with "~" is a mutant that is expected to survive. The first line of its
# comment starts with the kind of reason why, which is one of three:
#
#   "Equivalent" or "Stricter": the mutant does what the code does, or refuses where the code
#       refuses and more, where the contract only says what holds when the code says yes;
#   "A no-op control": not a bug but a change of a doc comment, one in each crate, which shows
#       that the crate's trial can pass at all;
#   "Outside the proofs": a bug in what the contracts do not claim. They prove partial
#       correctness only, so not that a loop ends (termination); the primitives let every VMX
#       instruction be refused, so no contract can demand that the guest is entered or goes on,
#       and any exit may stop the machine (the hardware's success); devices, such as the serial
#       port and the reset, are not part of the machine's state (devices); and a refusal code that
#       a contract states one way only.
#
# Any other mutant is expected to be killed, and its comment may not start with one of those.
set -uo pipefail
here=$(dirname "$(readlink -f "$0")")
self=$(readlink -f "$0")
source "$here/prove/env.sh"
export THREADS
SEP=' ¦ '
NL='⏎'
known=(rv_volumes rv_state rv_switch rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_nvme rv_area rv_nic rv_usb rv_vm rv_net rv_term rv_shell ratvisor)
mutants=$ROOT/build/mutants
declare -A KIND_TEXT=([equivalent]='equivalent or stricter' [control]='a no-op control'
  [outside]='outside the proofs')

# parse LINE: splits a line of the list into crate, name, old, new and expect; or says why not in
# why, and fails.
parse() {
  local line=$1 rest
  local -a field=()
  # An empty NEW leaves the line ending in " ¦ ", whose last blank an editor may drop.
  [[ $line == *' ¦' ]] && line+=' '
  rest=$line
  while [[ $rest == *"$SEP"* ]]; do
    field+=("${rest%%"$SEP"*}")
    rest=${rest#*"$SEP"}
  done
  field+=("$rest")
  [ ${#field[@]} = 4 ] || { why="${#field[@]} fields, not 4"; return 1; }
  [ "${field[0]}$SEP${field[1]}$SEP${field[2]}$SEP${field[3]}" = "$line" ] \
    || { why="its fields do not give it back"; return 1; }
  crate=${field[0]} expect=killed
  if [[ $crate == '~'* ]]; then crate=${crate#'~'} expect=survives; fi
  [[ " ${known[*]} " == *" $crate "* ]] || { why="no crate '$crate'"; return 1; }
  name=${field[1]}
  [[ $name =~ ^[a-z0-9][a-z0-9-]*$ ]] || { why="the name '$name' is not made of a-z, 0-9 and -"; return 1; }
  old=${field[2]//"$NL"/$'\n'}
  new=${field[3]//"$NL"/$'\n'}
  [ -n "$old" ] || { why="OLD is empty"; return 1; }
  [ "$old" != "$new" ] || { why="NEW is OLD"; return 1; }
}

# kind_of LINE: the kind of reason to survive that the first line of a mutant's comment gives, in
# kind (a key of KIND_TEXT); fails if it gives none.
kind_of() {
  case $1 in
    '# Equivalent'*|'# Stricter'*) kind=equivalent ;;
    '# A no-op control'*) kind=control ;;
    '# Outside the proofs'*) kind=outside ;;
    *) return 1 ;;
  esac
}

# occurrences FILE TEXT: how many times TEXT occurs in FILE, counted as mutate.sh counts.
occurrences() {
  python3 -c 'import sys; print(open(sys.argv[1]).read().count(sys.argv[2]))' "$1" "$2"
}

# shown TEXT: TEXT between ‹ and ›, with its line breaks as ⏎.
shown() { printf '‹%s›' "${1//$'\n'/$NL}"; }

# errors LOG: each error of a trial's log, as its first line, where it points (if it does), and the first
# line that it has below the source shown, with the byte 1F between the three. A message whose first line
# is only a long term goes on there: "`record {...}`", and below "has no field `x`".
errors() {
  awk 'function flush() { if (m != "") print m "\037" at "\037" more; m = at = more = "" }
       /^(error|warning): / || /^found [0-9]+ error/ { flush(); if (/^error: /) m = substr($0, 8); next }
       m == "" || more != "" { next }
       at == "" { if (/^ *--> /) { sub(/^ *--> /, ""); at = $0 } ; next }
       /^ *[0-9]* *\|/ || /^ *$/ { next }
       { sub(/^ */, ""); more = $0 }
       END { flush() }' "$1"
}

# only_name MSG MORE: whether an error of a written proof says no more than that a name or a field that it
# uses is not there. MSG and MORE are its first line and the first one below the source shown.
only_name() {
  case $1 in
    'module `'*'` has no `'*|'record `'*'` has no field `'*|'`'*'` has no field `'*|'`'*'` is not in scope'*|'`'*'` is not a field of record `'*)
      return 0 ;;
    '`'*'`')
      case $2 in 'has no field `'*|'has no `'*|'is not in scope'*) return 0 ;; esac ;;
  esac
  return 1
}

# try INDEX: tries one mutant, and sets verdict (killed, survived or error), text and, for one that was
# killed, how (goal, proof or name).
try() {
  local i=$1 crate=${C[$1]} name=${N[$1]} count out l goals= msg at more first= broken= named=1
  how=
  local -a open=() proofs=()
  count=$(occurrences "$ROOT/crates/$crate/src/lib.rt" "${O[$i]}")
  if [ "$count" != 1 ]; then
    verdict=error text="OLD occurs $count times in crates/$crate/src/lib.rt, not once"
    return
  fi
  rm -rf "${mutants:?}/out-$name"
  out=$(bash "$here/mutate.sh" "$crate" "$name" "${O[$i]}" "${W[$i]}" 2>&1)
  rm -rf "${mutants:?}/out-$name"          # the trial's cache; the copy and the log stay
  verdict=error text="mutate.sh said: $(tail -n 1 <<< "$out")"
  while IFS= read -r l; do
    case $l in
      "$name: SURVIVED") verdict=survived text=SURVIVED ;;
      "$name: killed ("*) verdict=killed goals=${l#"$name: killed ("} goals=${goals%% *} ;;
    esac
  done <<< "$out"
  [ "$verdict" = killed ] || return 0
  # What failed, by the log. A goal that a function's tactic leaves open, or a written proof (in
  # proofs/ or specs/) that no longer goes through, kills the mutant. Any other error in the code
  # says that the mutant does not compile, and could not be tried.
  while IFS=$'\037' read -r msg at more; do
    at=${at#*/build/mutants/"$name"/}
    case $at:$msg in
      proofs/*|specs/*)
        proofs+=("$at")
        only_name "$msg" "$more" || { [ -z "$named" ] || first=$msg; named=; }
        first=${first:-$msg} ;;
      src/*:'`'*'` has goals that its tactic'*) msg=${msg#'`'} open+=("${msg%%'`'*}") ;;
      src/*:'computed as'*) proofs+=("$at") named= first=${first:-$msg} ;;
      src/*) broken=${broken:-"does not compile, at $at: ${msg:0:80}"} ;;
      *) broken=${broken:-"the trial failed: ${msg:0:80}"} ;;
    esac
  done < <(errors "$mutants/$name.log")
  if [ -n "$broken" ]; then
    verdict=error text=$broken
  elif [ ${#open[@]} != 0 ] && [ ${#proofs[@]} != 0 ]; then
    how=goal
    text="killed ($goals goals open: $(printf '%s\n' "${open[@]}" | sort -u | paste -sd ' ');"
    text+=" and the proof at ${proofs[*]} fails)"
  elif [ ${#open[@]} != 0 ]; then
    how=goal
    text="killed ($goals goals open: $(printf '%s\n' "${open[@]}" | sort -u | paste -sd ' '))"
  elif [ ${#proofs[@]} != 0 ] && [ -n "$named" ]; then
    how=name
    text="killed (ONLY NAMES: the proof at ${proofs[*]} names what is not there: ${first:0:70})"
  elif [ ${#proofs[@]} != 0 ]; then
    how=proof
    text="killed (no goal open; the proof at ${proofs[*]} fails: ${first:0:70})"
  else
    verdict=error text="the trial failed, and its log names no error: $mutants/$name.log"
  fi
}

# row INDEX TEXT: a mutant's crate, name and TEXT, in the columns of the summary's lists.
row() { printf '%-9s  %-36s  %s' "${C[$1]}" "${N[$1]}" "$2"; }

main() {
  local check= arg line n=0 first bad=0 i k total why crate name old new expect start block kind
  local -a names=() order=() C=() N=() O=() W=() E=() K=() L=()
  local -A seen=() index=()
  for arg in "$@"; do
    case $arg in
      --check) check=1 ;;
      -*) echo "usage: mutants.sh [--check] [NAME...]" >&2; exit 2 ;;
      *) names+=("$arg") ;;
    esac
  done

  # Read the whole list first: a line that does not read back stops everything. block is the
  # first line of the comment right above the line read, if there is one.
  first=$(grep -n -m1 "^  cat <<'MUTANTS'\$" "$self" | cut -d: -f1)
  block=
  while IFS= read -r line; do
    n=$((n + 1))
    case $line in
      '') block=; continue ;;
      '#'*) [ -n "$block" ] || block=$line; continue ;;
    esac
    if ! parse "$line"; then
      echo "mutants.sh: line $((first + n)): $why: $line" >&2; bad=1 block=; continue
    fi
    kind=
    if [ -z "$block" ]; then
      echo "mutants.sh: line $((first + n)): $name has no comment right above it" >&2; bad=1
    elif [ "$expect" = survives ] && ! kind_of "$block"; then
      echo "mutants.sh: line $((first + n)): $name is marked ~, but its comment does not start" \
        "with \"Equivalent\", \"Stricter\", \"A no-op control\" or \"Outside the proofs\"" >&2; bad=1
    elif [ "$expect" = killed ] && kind_of "$block"; then
      echo "mutants.sh: line $((first + n)): $name is not marked ~, but its comment gives a reason" \
        "to survive" >&2; bad=1 kind=
    fi
    block=
    if [ -n "${seen[$name]:-}" ]; then
      echo "mutants.sh: line $((first + n)): $name is there twice" >&2; bad=1; continue
    fi
    seen[$name]=1 index[$name]=${#N[@]}
    C+=("$crate") N+=("$name") O+=("$old") W+=("$new") E+=("$expect") K+=("$kind")
    L+=($((first + n)))
  done < <(list)
  [ $bad = 0 ] || exit 2
  if [ ${#names[@]} = 0 ]; then
    order=("${!N[@]}")
  else
    for name in "${names[@]}"; do
      [ -n "${index[$name]:-}" ] || { echo "mutants.sh: no mutant $name" >&2; exit 2; }
      order+=("${index[$name]}")
    done
  fi
  total=${#order[@]}
  local -A bykind=([equivalent]=0 [control]=0 [outside]=0)

  if [ -n "$check" ]; then
    local tokill=0 tosurvive=0
    for i in "${order[@]}"; do
      if [ "${E[$i]}" = killed ]; then
        tokill=$((tokill + 1))
        printf 'line %d: %s %s, expected to be killed\n' "${L[$i]}" "${C[$i]}" "${N[$i]}"
      else
        tosurvive=$((tosurvive + 1)) bykind[${K[$i]}]=$((bykind[${K[$i]}] + 1))
        printf 'line %d: %s %s, expected to survive (%s)\n' "${L[$i]}" "${C[$i]}" "${N[$i]}" \
          "${KIND_TEXT[${K[$i]}]}"
      fi
      printf '    old %s\n    new %s\n' "$(shown "${O[$i]}")" "$(shown "${W[$i]}")"
      n=$(occurrences "$ROOT/crates/${C[$i]}/src/lib.rt" "${O[$i]}")
      if [ "$n" != 1 ]; then
        printf '    OLD occurs %s times in crates/%s/src/lib.rt, not once\n' "$n" "${C[$i]}"; bad=1
      fi
    done
    echo "mutants.sh: $total mutants read back: $tokill expected to be killed, $tosurvive to survive" \
      "(${bykind[equivalent]} equivalent or stricter, ${bykind[control]} no-op controls," \
      "${bykind[outside]} outside the proofs)"
    if [ $bad = 0 ]; then
      echo "mutants.sh: each OLD found once"
    else
      echo "mutants.sh: some OLD is not found exactly once"
    fi
    exit $((bad * 2))
  fi

  for crate in "${known[@]}"; do
    [ -s "${RV_OUT:-$ROOT/build/proved}/$crate.typing" ] \
      || { echo "mutants.sh: $crate is not proved: run tools/prove.sh first" >&2; exit 2; }
  done
  local killed=0 wrongly=0 expected=0 unexpected=0 errors=0
  local -a kept=() lost=() wrong=() failed=() named_only=()
  local -A byhow=([goal]=0 [proof]=0 [name]=0)
  start=$SECONDS
  k=0
  for i in "${order[@]}"; do
    k=$((k + 1))
    try "$i"
    case $verdict in
      killed)
        byhow[$how]=$((byhow[$how] + 1))
        [ "$how" != name ] || named_only+=("$(row "$i" "$text")")
        if [ "${E[$i]}" = killed ]; then
          killed=$((killed + 1))
        else
          wrongly=$((wrongly + 1)) text+=", though the list expects it to survive"
          wrong+=("$(row "$i" "$text")")
        fi ;;
      survived)
        if [ "${E[$i]}" = survives ]; then
          expected=$((expected + 1)) text="survived, as expected"
          bykind[${K[$i]}]=$((bykind[${K[$i]}] + 1))
          kept+=("$(row "$i" "$text (${KIND_TEXT[${K[$i]}]})")")
        else
          unexpected=$((unexpected + 1))
          lost+=("$(row "$i" "$text")")
        fi ;;
      error)
        errors=$((errors + 1)) text="ERROR: $text"
        failed+=("$(row "$i" "$text")") ;;
    esac
    printf '%3d/%d  %-9s  %-36s  %s\n' "$k" "$total" "${C[$i]}" "${N[$i]}" "$text"
  done

  echo "mutants.sh: $((killed + wrongly)) of $total killed, $((expected + unexpected)) survived" \
    "($expected as expected), $errors could not be tried, in $((SECONDS - start)) s"
  printf '  %-47s %4d\n' 'killed, as the list expects' "$killed"
  printf '  %-47s %4d\n' 'killed, though the list expects it to survive' "$wrongly"
  printf '  %-47s %4d\n' 'of those killed: by an open goal' "${byhow[goal]}" \
    '  by a written proof that fails' "${byhow[proof]}" '  only by names that are gone' "${byhow[name]}"
  printf '  %-47s %4d  (%d equivalent or stricter, %d no-op controls, %d outside the proofs)\n' \
    'survived, as the list expects' "$expected" "${bykind[equivalent]}" "${bykind[control]}" \
    "${bykind[outside]}"
  printf '  %-47s %4d\n' 'survived, though the list expects it killed' "$unexpected"
  printf '  %-47s %4d\n' 'could not be tried' "$errors"
  if [ ${#kept[@]} != 0 ]; then
    echo "survived, as the list expects:"
    printf '  %s\n' "${kept[@]}"
  fi
  if [ ${#lost[@]} != 0 ]; then
    echo "survived, though the list expects it to be killed:"
    printf '  %s\n' "${lost[@]}"
  fi
  if [ ${#named_only[@]} != 0 ]; then
    echo "killed only by names that are gone, which is not evidence that the bug is seen:"
    printf '  %s\n' "${named_only[@]}"
  fi
  if [ ${#wrong[@]} != 0 ]; then
    echo "killed, though the list expects it to survive:"
    printf '  %s\n' "${wrong[@]}"
  fi
  if [ ${#failed[@]} != 0 ]; then
    echo "could not be tried:"
    printf '  %s\n' "${failed[@]}"
  fi
  if [ $wrongly != 0 ]; then
    echo "mutants.sh: the list is wrong about $wrongly mutant(s) marked ~: they were killed"
  fi
  if [ $unexpected != 0 ]; then
    echo "mutants.sh: $unexpected mutant(s) survived that the list expects to be killed"
  fi
  if [ $errors != 0 ]; then exit 2; fi
  if [ $unexpected != 0 ] || [ $wrongly != 0 ]; then exit 1; fi
  exit 0
}

# The mutants, by crate, each under a comment that says what goes wrong.
list() {
  cat <<'MUTANTS'
# ---- rv_hw: the helpers that the checks are made of

# A no-op control, so it survives: a doc comment of rv_hw changes, which shows that its trial can
# pass.
~rv_hw ¦ x-baseline-hw ¦ /// Whether bit `index` of `value` is on. ¦ /// Whether bit `index` of `value` is set.
# bit tests the bit above the one that it is asked for.
rv_hw ¦ hw-bit-off-by-one ¦ (value >> index) % 2 == 1 ¦ (value >> index) / 2 % 2 == 1
# within does not complement the mask: 1 is taken to be within 0.
rv_hw ¦ hw-within-mask-not-complemented ¦ value & !mask == 0 ¦ value & mask == 0
# admits swaps the halves of a capability: the bits that must be on and those that may be.
rv_hw ¦ hw-admits-halves-swapped ¦ within(capability % 0x1_0000_0000, value) && within(value, capability / 0x1_0000_0000) ¦ within(capability / 0x1_0000_0000, value) && within(value, capability % 0x1_0000_0000)
# admits forgets the bits that must be on.
rv_hw ¦ hw-admits-must-be-one-unchecked ¦ within(capability % 0x1_0000_0000, value) && ¦

# ---- rv_screen: nothing outside the screen or the kept text

# A no-op control, so it survives: a doc comment of rv_screen changes, which shows that its trial can
# pass at all.
~rv_screen ¦ x-baseline-screen ¦ /// The title while the console is shown. ¦ /// The title that the console has.

# Eight pixels that start on the screen and end past its right edge.
rv_screen ¦ screen-past-right ¦ if x + 8 <= hw_screen_width(hw) ¦ if x <= hw_screen_width(hw)

# The row below the last one.
rv_screen ¦ screen-past-bottom ¦ y < hw_screen_height(hw) { ¦ y <= hw_screen_height(hw) {

# A byte past the end of a kept line.
rv_screen ¦ screen-text-past-column ¦ while i < text.len() && at < MOST_COLUMNS { ¦ while i < text.len() && at <= MOST_COLUMNS {

# The kept lines are used once, not in turn.
rv_screen ¦ screen-text-past-line ¦ let line = number % KEPT; ¦ let line = number;

# A byte above 126 has no glyph.
rv_screen ¦ screen-glyph-past-font ¦ if byte >= 32 && byte < 127 { ¦ if byte >= 32 {

# ---- rv_shell: the kept commands

# The kept commands are read as if there were a place for each.
rv_shell ¦ shell-past-command ¦ let place = (past.at % PAST) as usize; ¦ let place = past.at as usize;

# ---- rv_serial: what it may touch (its contracts say nothing of the bytes that it sends)

# A no-op control, so it survives: a doc comment of rv_serial changes, which shows that its trial
# can pass.
~rv_serial ¦ x-baseline-serial ¦ /// Sends the bytes of a text. ¦ /// Sends each byte of a text.
# The second serial port, whose registers the hypervisor may not use.
rv_serial ¦ serial-com2 ¦ const COM1: u16 = 0x3f8; ¦ const COM1: u16 = 0x2f8;
# A digit is not cut to four bits, so the table of digits is read past its end.
rv_serial ¦ serial-hex-digit-unmasked ¦ digits[((value >> shift) % 16) as usize] ¦ digits[(value >> shift) as usize]
# The text is read one byte past its end.
rv_serial ¦ serial-text-past-end ¦ while i < text.len() { ¦ while i <= text.len() {
# Outside the proofs (termination), so it survives: the wait for the transmitter never counts, so
# a port that never gets ready hangs the hypervisor. Only partial correctness is proved: no crate
# is #[total], so no contract says that a function returns.
~rv_serial ¦ serial-wait-forever ¦ tries += 1; ¦
# Equivalent, so it survives: shift goes down from 64 by fours, so it is above 0 exactly when it
# is 4 or more.
~rv_serial ¦ serial-hex-loop-at-least-4 ¦ while shift > 0 { ¦ while shift >= 4 {
# Outside the proofs (devices), so it survives: the last digit of a number is never sent. The
# serial port is a device, outside the machine's state, so no contract says what bytes it gets.
~rv_serial ¦ x-serial-hex-15-digits ¦ while shift > 0 { ¦ while shift > 4 {

# ---- rv_shell: the machines' memory, and the shell

# A no-op control, so it survives: a doc comment of rv_shell changes, which shows that its trial
# can pass.
~rv_shell ¦ x-baseline-shell ¦ /// Lists the machines, and which ¦ /// Lists every machine, and which
# A new machine may share its last MiB with the one above it.
rv_shell ¦ shell-overlap-above ¦ vms.base[i] < base + size && ¦ vms.base[i] + 1 < base + size &&
# A new machine may start in the last MiB of the one below it.
rv_shell ¦ shell-overlap-below ¦ base < vms.base[i] + vms.size[i] ¦ base + 1 < vms.base[i] + vms.size[i]
# A machine's memory may end one MiB past the pool.
rv_shell ¦ shell-past-pool ¦ base + size > vms.pool_base + vms.pool_size ¦ base + size > vms.pool_base + vms.pool_size + 1
# The last machine of the table is not looked at.
rv_shell ¦ shell-last-machine-unchecked ¦ while i < MAX_VMS {⏎        if vms.state[i] != ABSENT && vms.base[i] != 0 {⏎            if ¦ while i < MAX_VMS - 1 {⏎        if vms.state[i] != ABSENT && vms.base[i] != 0 {⏎            if
# The memory recorded is not the memory that was found free.
rv_shell ¦ shell-other-place ¦ vms.base[slot] = place;⏎    vms.size[slot] = size; ¦ vms.base[slot] = place + 1;⏎    vms.size[slot] = size;
# A machine is made although no free range was found.
rv_shell ¦ shell-not-found-goes-on ¦     if found { place } else { 0 } ¦     if found || place != 0 { place } else { 0 }
# A machine that is deleted stays, and keeps its memory.
rv_shell ¦ shell-delete-nothing ¦     vms.state[number] = ABSENT; ¦     vms.state[number] = STOPPED;
# Deleting a machine deletes the first one too, which may run.
rv_shell ¦ shell-delete-another-too ¦     vms.state[number] = ABSENT; ¦     vms.state[number] = ABSENT;⏎    vms.state[0] = ABSENT;
# A machine that runs can be deleted, and its memory given to another.
rv_shell ¦ shell-delete-running ¦ vms.state[number] != STOPPED ¦ vms.state[number] == ABSENT
# A key past the end of the line is written there.
rv_shell ¦ shell-line-one-too-long ¦ if line.len < LINE { ¦ if line.len <= LINE {
# Backspace on an empty line.
rv_shell ¦ shell-backspace-empty ¦ if shell.typed.len > 0 { ¦ if true {
# The pool may lie below 4 GiB, where the hypervisor is.
rv_shell ¦ shell-pool-anywhere ¦ if pool >= 4 && ¦ if pool >= 3 &&
# The pool has one gigabyte more than the firmware was denied.
rv_shell ¦ shell-pool-too-long ¦ (pool_end - pool) * 1024 ¦ (pool_end - pool + 1) * 1024

# ---- rv_tables: the memory of virtual machines

# The firmware can reach the last gigabyte of the virtual machines' memory.
rv_tables ¦ tables-pool-last-gigabyte ¦ i < layout.pool_end { ¦ i + 1 < layout.pool_end {
# The firmware can reach all of it.
rv_tables ¦ tables-pool-mapped ¦ } else if layout.pool <= i && i < layout.pool_end {⏎            // The virtual machines': no entry.⏎        } else { ¦ } else {
# The layout may put it where the first four gigabytes' tables would map it.
rv_tables ¦ tables-pool-below-4g ¦ && layout.pool >= 4 ¦ && layout.pool >= 3

# ---- rv_tables: the layout

# A no-op control, so it survives: a doc comment of rv_tables changes, which shows that its trial
# can pass.
~rv_tables ¦ x-baseline-tables ¦ /// Where a page of the hypervisor's is in memory. ¦ /// Where a page of the hypervisor's lies in memory.
# The hypervisor need not start on a 2 MiB boundary: the 2 MiB page below it, which the guest
# keeps, maps its first bytes.
rv_tables ¦ tables-fits-base-unaligned ¦ layout.base % 0x20_0000 == 0⏎        && layout.size ¦ layout.size
# Its size need not be whole 2 MiB pages: the EPT hides only whole ones, so the guest keeps the
# page that holds its last bytes.
rv_tables ¦ x-tables-fits-size-unaligned ¦         && layout.size % 0x20_0000 == 0⏎ ¦
# Equivalent, so it survives: the hypervisor need not have 2 MiB, but the other checks imply it:
# its six pages lie above its base and below its end, and its size is a multiple of 2 MiB.
~rv_tables ¦ x-tables-fits-size-check-dropped ¦         && layout.size >= 0x20_0000⏎ ¦
# Its pages, and with them the EPT, may lie below the hypervisor, in the guest's memory.
rv_tables ¦ tables-fits-pages-below-base ¦ && layout.base <= layout.pages ¦
# Its pages need not be on a page boundary.
rv_tables ¦ x-tables-fits-pages-unaligned ¦         && layout.pages % 4096 == 0⏎ ¦
# The hypervisor may cross a 1 GiB boundary, and its part in the next gigabyte keeps the 1 GiB
# page that maps it to the guest.
rv_tables ¦ tables-fits-no-gigabyte-window ¦ && layout.base / 0x20_0000 % 512 + layout.size / 0x20_0000 <= 512 ¦
# Room for five of the six pages: the last EPT table may lie outside the hypervisor's memory.
rv_tables ¦ tables-fits-eight-pages ¦ layout.pages + 4096 * 10 ¦ layout.pages + 4096 * 9
# Room for one gate of the host's interrupt table, not for 256.
rv_tables ¦ tables-fits-idt-one-gate ¦ layout.idt + 4096 <= ¦ layout.idt + 16 <=
# The host's PML4 need not be on a page boundary.
rv_tables ¦ tables-fits-pml4-unaligned ¦ && layout.pml4 % 4096 == 0 ¦
# The host's PML4 may lie below the hypervisor, in memory that the guest keeps.
rv_tables ¦ x-tables-fits-pml4-below-base ¦         && layout.base <= layout.pml4⏎ ¦
# The host's interrupt table may lie below the hypervisor, in memory that the guest keeps.
rv_tables ¦ x-tables-fits-idt-below-base ¦         && layout.base <= layout.idt⏎ ¦
# The host's task segment may lie below the hypervisor, in memory that the guest keeps.
rv_tables ¦ x-tables-fits-tss-below-base ¦         && layout.base <= layout.tss⏎ ¦
# The hypervisor must be at least 4 MiB, so a 2 MiB one that fits is refused (killed by
# layout_fits's `complete`: it says yes to every layout that fits).
rv_tables ¦ tables-fits-size-4m ¦ && layout.size >= 0x20_0000 ¦ && layout.size >= 0x40_0000

# ---- rv_tables: the MSR bitmap

# The guest's writes to IA32_APIC_BASE stay with it: it could move the local APIC over the
# hypervisor's memory.
rv_tables ¦ tables-bitmap-no-apic-base ¦ page[256] = 1 << 27; ¦
# The guest's writes to IA32_MISC_ENABLE stay with it: it could turn no-execute off (XD disable,
# bit 34), which the host's EFER needs at each exit.
rv_tables ¦ tables-bitmap-no-misc-enable ¦ page[262] = 1 << 32; ¦
# The bit of IA32_MISC_ENABLE in the bitmap of reads, so the guest's writes to it stay with it.
rv_tables ¦ tables-bitmap-misc-enable-read-half ¦ page[262] = 1 << 32; ¦ page[6] = 1 << 32;
# The bit of MSR 0x1a1 in place of IA32_MISC_ENABLE's (0x1a0), whose writes stay with the guest.
rv_tables ¦ tables-bitmap-misc-enable-next-msr ¦ page[262] = 1 << 32; ¦ page[262] = 1 << 33;
# The other half of the word: MSRs 0x540 to 0x55f in place of processor trace's 0x560 to 0x57f.
rv_tables ¦ tables-bitmap-pt-wrong-half ¦ page[277] = 0xffff_ffff_0000_0000; ¦ page[277] = 0x0000_0000_ffff_ffff;
# IA32_DS_AREA in the bitmap of reads, so the guest's writes to it stay with the guest.
rv_tables ¦ tables-bitmap-ds-area-read-half ¦ page[280] = 1; ¦ page[24] = 1;
# Only the first of the two MSRs of hardware feedback.
rv_tables ¦ tables-bitmap-feedback-one ¦ page[351] = 3 << 16; ¦ page[351] = 1 << 16;
# The bit of IA32_PEBS_ENABLE in the word before its own, where it stands for MSR 0x3b1.
rv_tables ¦ tables-bitmap-pebs-wrong-word ¦ page[271] = 1 << 49; ¦ page[270] = 1 << 49;

# ---- rv_tables: the EPT and the regions

# The hypervisor's own gigabyte has no hole: the guest reaches all of its memory.
rv_tables ¦ tables-ept-own-gigabyte-mapped ¦ let mine = g == layout.base >> 30; ¦ let mine = false;
# The first 2 MiB of the hypervisor are mapped to the guest.
rv_tables ¦ tables-ept-first-2m-mapped ¦ if mine && first <= i && i < end { ¦ if mine && first < i && i < end {
# Only half of the hypervisor is left out of the EPT.
rv_tables ¦ tables-ept-half-hidden ¦ let end = first + (layout.size >> 21); ¦ let end = first + (layout.size >> 22);
# The gigabytes from the fifth on are uncached whatever the MTRRs say.
rv_tables ¦ tables-ept-gigabytes-uncached ¦ (i << 30) + 0x87 + 8 * leaf_type(config, i << 30, 30, 1 << 30) ¦ (i << 30) + 0x87
# The first four gigabytes are write-back whatever the MTRRs say: the bug that froze the mini PC.
rv_tables ¦ tables-ept-megabytes-write-back ¦ start + 0x87 + 8 * leaf_type(config, start, 21, 1 << 21) ¦ start + 0x87 + 8 * 6
# A 2 MiB page takes the type of the 2 MiB below it.
rv_tables ¦ tables-ept-megabytes-type-shifted ¦ leaf_type(config, start, 21, 1 << 21) ¦ leaf_type(config, start - (1 << 21), 21, 1 << 21)
# Twice as many gigabytes are mapped as the processor can address.
rv_tables ¦ tables-ept-beyond-physical ¦ 1 << (physical_bits - 30) ¦ 1 << (physical_bits - 29)
# With 38 physical bits all 512 gigabytes are mapped, twice as many as the processor can address.
rv_tables ¦ x-tables-ept-cap-38 ¦ if physical_bits >= 39 { 512 } ¦ if physical_bits >= 38 { 512 }
# Each table of 2 MiB pages maps the first gigabyte.
rv_tables ¦ x-tables-ept-megabytes-low-gigabyte ¦ let start = (g << 30) + (i << 21); ¦ let start = i << 21;
# The guest reaches the last page of the IOMMU's registers.
rv_tables ¦ dma-last-register-page ¦ if layout.dma <= number && number < layout.dma_end { ¦ if layout.dma <= number && number + 1 < layout.dma_end {
# It reaches all of them: their 2 MiB stay one page.
rv_tables ¦ dma-not-split ¦ } else if g * 512 + i == layout.dma / 512 { ¦ } else if g * 512 + i == layout.dma / 512 && false {
# The table of 4 KiB pages is never stored.
rv_tables ¦ dma-small-not-stored ¦     hw_store_page(hw, PAGE_EPT_SMALL, &small);⏎ ¦
# A page of 4 KiB maps the one after it.
rv_tables ¦ dma-small-moved ¦ let start = number << 12; ¦ let start = (number + 1) << 12;
# The registers may cross into the next 2 MiB, which has no table of 4 KiB pages.
rv_tables ¦ dma-registers-cross ¦         && layout.dma_end <= layout.dma / 512 * 512 + 512⏎ ¦
# A device gets another page than the EPT's first table.
rv_tables ¦ dma-devices-other-table ¦ let root = page_address(layout, PAGE_EPT_ROOT); ¦ let root = page_address(layout, PAGE_EPT_GIGABYTES);
# Devices pass untranslated (translation type 2).
rv_tables ¦ dma-devices-pass ¦ { root + 1 } else { 0x102 } ¦ { root + 9 } else { 0x102 }
# A bus is left without a table.
rv_tables ¦ dma-buses-short ¦ table[i as usize] = place + 1; ¦ table[i as usize] = if i < 510 { place + 1 } else { 0 };
# Outside the proofs (devices), so it survives: the units are never turned on.
~rv_tables ¦ x-dma-never-on ¦     hw_dma_put(hw, unit, UNIT_COMMAND, 0x8000_0000, false);⏎    unit_wait(hw, unit, UNIT_STATUS, false, 31, true) ¦     true
# The first four gigabytes all name the first table of 2 MiB pages.
rv_tables ¦ tables-ept-one-megabytes-table ¦ page_address(layout, PAGE_EPT_MEGABYTES + i) + EPT_TABLE ¦ page_address(layout, PAGE_EPT_MEGABYTES) + EPT_TABLE
# The top table points to the table of 2 MiB pages, not to that of gigabytes.
rv_tables ¦ tables-ept-root-to-megabytes ¦ table[0] = page_address(layout, PAGE_EPT_GIGABYTES) + EPT_TABLE; ¦ table[0] = page_address(layout, PAGE_EPT_MEGABYTES) + EPT_TABLE;
# The table of the fourth gigabyte is never stored.
rv_tables ¦ tables-store-no-megabytes ¦ let megabytes = ept_megabytes(layout, config, 3);⏎    hw_store_page(hw, PAGE_EPT_MEGABYTES + 3, &megabytes); ¦ let megabytes = ept_megabytes(layout, config, 3);

# ---- rv_tables: the memory types of the MTRRs

# Where write-through and write-back ranges overlap, the type is write-back (the SDM: write-through).
rv_tables ¦ tables-mtrr-overlap-write-back ¦ (a == 6 && b == 4) {⏎        4⏎ ¦ (a == 6 && b == 4) {⏎        6⏎
# A variable range that is not valid (mask bit 11 clear) counts.
rv_tables ¦ tables-mtrr-invalid-range-counts ¦     if !bit(mask, 11) {⏎        return 0;⏎    }⏎ ¦ 
# A range that covers part of a region is taken as covering all of it.
rv_tables ¦ tables-mtrr-part-as-whole ¦ if bits % size == 0 { 1 } else { 2 } ¦ if bits % size == 0 { 1 } else { 1 }
# A range smaller than a region counts as part of every region, wherever it is.
rv_tables ¦ tables-mtrr-small-range-everywhere ¦     let high = bits / size * size;⏎ ¦     let high = if bits % size == 0 { bits } else { 0 };⏎
# A region of more than one type, or a reserved type, becomes write-back instead of uncacheable.
rv_tables ¦ tables-mtrr-mixed-write-back ¦ if t == 1 || t == 4 || t == 5 || t == 6 { t } else { 0 } ¦ if t == 1 || t == 4 || t == 5 || t == 6 { t } else { 6 }
# Memory that no range covers is write-back, whatever the default type.
rv_tables ¦ tables-mtrr-default-ignored ¦ if found == UNCOVERED { sane(config.mtrr_def % 256) } else { found } ¦ if found == UNCOVERED { 6 } else { found }
# The MTRRs count even while they are off.
rv_tables ¦ tables-mtrr-off-ignored ¦     if !bit(config.mtrr_def, 11) {⏎        return 0;⏎    }⏎ ¦ 
# The fixed ranges are taken as on by the wrong bit of IA32_MTRR_DEF_TYPE.
rv_tables ¦ tables-mtrr-fixed-wrong-bit ¦ if start < 0x10_0000 && bit(config.mtrr_def, 10) { ¦ if start < 0x10_0000 && bit(config.mtrr_def, 9) {

# The VMCS region is never stored, so it lacks the revision.
rv_tables ¦ tables-regions-no-vmcs ¦ hw_store_page(hw, PAGE_VMCS, &page); ¦
# The regions carry the shadow-VMCS indicator (bit 31) beside the revision.
rv_tables ¦ tables-region-shadow-indicator ¦ page[0] = revision; ¦ page[0] = revision | 0x8000_0000;

# ---- rv_setup: VMX is there, and the firmware has left it on

# A no-op control, so it survives: a doc comment of rv_setup changes, which shows that its trial
# can pass.
~rv_setup ¦ x-baseline-setup ¦ /// A memory type that a PAT entry may name. ¦ /// A memory type that a PAT entry may hold.
# The CPUID bit of SMX in place of that of VMX.
rv_setup ¦ setup-vmx-cpuid-bit ¦ if !bit(id[2] as u64, 5) { ¦ if !bit(id[2] as u64, 6) {
# CPUID is not asked whether the processor has VMX: IA32_FEATURE_CONTROL gets VMX outside SMX
# (bit 2) on a processor without it, and WRMSR raises #GP.
rv_setup ¦ setup-vmx-cpuid-unchecked ¦     if !bit(id[2] as u64, 5) {⏎        return NO_VMX;⏎    }⏎ ¦
# IA32_FEATURE_CONTROL is written before CPUID is asked whether the processor has VMX: on one
# without, WRMSR raises #GP.
rv_setup ¦ setup-feature-written-before-cpuid ¦     if !bit(id[2] as u64, 5) {⏎        return NO_VMX;⏎    }⏎    let found = hw_rdmsr(hw, MSR_FEATURE_CONTROL);⏎    if !bit(found, 0) {⏎        hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5);⏎    }⏎ ¦     let found = hw_rdmsr(hw, MSR_FEATURE_CONTROL);⏎    if !bit(found, 0) {⏎        hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5);⏎    }⏎    if !bit(id[2] as u64, 5) {⏎        return NO_VMX;⏎    }⏎
# A firmware that has locked VMX off outside SMX is taken: VMXON would fault.
rv_setup ¦ setup-vmx-outside-smx-unchecked ¦ if !bit(feature, 0) || !bit(feature, 2) { ¦ if !bit(feature, 0) {
# IA32_FEATURE_CONTROL is locked without VMX outside SMX, which leaves VMX off until the next reset.
rv_setup ¦ setup-feature-locked-without-vmx ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5); ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 1);
# IA32_FEATURE_CONTROL gets VMX outside SMX but not its lock, without which VMXON faults.
rv_setup ¦ setup-feature-allowed-not-locked ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5); ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 4);
# IA32_FEATURE_CONTROL also gets VMX inside SMX (bit 1), which a processor without SMX does not
# have: WRMSR raises #GP.
rv_setup ¦ setup-feature-smx-too ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5); ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 7);
# The firmware's other bits of IA32_FEATURE_CONTROL are dropped as it is locked, and stay off
# until the next reset.
rv_setup ¦ setup-feature-firmware-bits-dropped ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5); ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, 5);
# IA32_FEATURE_CONTROL is never written: where the firmware left it unlocked, ratvisor never
# starts.
rv_setup ¦ setup-feature-never-written ¦ hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5); ¦
# IA32_FEATURE_CONTROL is written exactly when it is locked, when WRMSR raises #GP, and never
# when it is not.
rv_setup ¦ setup-feature-written-when-locked ¦ if !bit(found, 0) { ¦ if bit(found, 0) {
# IA32_FEATURE_CONTROL is written whether it is locked or not: once it is, WRMSR raises #GP, and
# firmware normally locks it.
rv_setup ¦ x-setup-feature-write-when-locked ¦     if !bit(found, 0) {⏎        hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5);⏎    } ¦     hw_wrmsr(hw, MSR_FEATURE_CONTROL, found | 5);
# Bit 54 of IA32_VMX_BASIC in place of bit 55, which says that the TRUE capabilities are there.
rv_setup ¦ setup-true-controls-bit ¦ if !bit(hw_rdmsr(hw, MSR_VMX_BASIC), 55) { ¦ if !bit(hw_rdmsr(hw, MSR_VMX_BASIC), 54) {
# probe calls vmx_there but does not look at its answer.
rv_setup ¦ setup-probe-vmx-unchecked ¦ let status = vmx_there(hw);⏎    if status != 0 {⏎        return status;⏎    } ¦ vmx_there(hw);
# probe calls fixed_controls_fit but does not look at its answer.
rv_setup ¦ x-setup-probe-fixed-unchecked ¦     let status = fixed_controls_fit(hw);⏎    if status != 0 {⏎        return status;⏎    } ¦     fixed_controls_fit(hw);

# ---- rv_setup: the controls that are the same on every processor

# The pin-based controls are not checked against what the processor allows.
rv_setup ¦ x-setup-pin-unchecked ¦ if !admits(hw_rdmsr(hw, MSR_VMX_TRUE_PIN), PIN_VALUE) { ¦ if false && !admits(hw_rdmsr(hw, MSR_VMX_TRUE_PIN), PIN_VALUE) {
# The entry controls are checked only as they are with the guest in long mode: an exit that
# records 32-bit mode leaves controls that the processor may refuse.
rv_setup ¦ setup-entry-32-unchecked ¦ if !admits(entry, ENTRY_VALUE) || !admits(entry, ENTRY_VALUE_32) { ¦ if !admits(entry, ENTRY_VALUE) {
# The exit controls are checked against the capability of the entry controls.
rv_setup ¦ setup-exit-controls-wrong-msr ¦ admits(hw_rdmsr(hw, MSR_VMX_TRUE_EXIT), EXIT_VALUE) ¦ admits(hw_rdmsr(hw, MSR_VMX_TRUE_ENTRY), EXIT_VALUE)
# No MSR bitmap (bit 28): every RDMSR and WRMSR of the guest comes to the host.
rv_setup ¦ setup-primary-no-msr-bitmap ¦ const PRIMARY_VALUE: u64 = 0x9400_61f2; ¦ const PRIMARY_VALUE: u64 = 0x8400_61f2;

# ---- rv_setup: the controls that ratvisor chooses

# The revision of the regions is not checked against IA32_VMX_BASIC.
rv_setup ¦ setup-revision-unchecked ¦ if config.revision != hw_rdmsr(hw, MSR_VMX_BASIC) % 0x8000_0000 {⏎        return BAD_REVISION;⏎    } ¦
# The revision is compared with 32 bits of IA32_VMX_BASIC, not with 31.
rv_setup ¦ setup-revision-32-bits ¦ if config.revision != hw_rdmsr(hw, MSR_VMX_BASIC) % 0x8000_0000 { ¦ if config.revision != hw_rdmsr(hw, MSR_VMX_BASIC) % 0x1_0000_0000 {
# The secondary controls are not checked against what the processor allows.
rv_setup ¦ setup-secondary-capability-unchecked ¦ !admits(hw_rdmsr(hw, MSR_VMX_SECONDARY), config.secondary)⏎        || !within(SECONDARY_NEEDED ¦ !within(SECONDARY_NEEDED
# EPT and the unrestricted guest may be off: without EPT the guest reaches all of memory.
rv_setup ¦ setup-secondary-needed-unchecked ¦ || !within(SECONDARY_NEEDED, config.secondary) ¦
# Secondary controls other than those that ratvisor wants may be on.
rv_setup ¦ setup-secondary-liked-unchecked ¦ || !within(config.secondary, SECONDARY_NEEDED + SECONDARY_LIKED) ¦
# EPT whose tables need not be write-back memory (bit 14), as the EPT pointer says they are.
rv_setup ¦ setup-ept-wb-unchecked ¦ || !bit(ept, 14) ¦
# EPT without pages of 1 GiB (bit 17), which the table of gigabytes is made of.
rv_setup ¦ setup-ept-1g-unchecked ¦ || !bit(ept, 17) ¦
# No INVEPT of every context (bit 26), which the assembly layer runs before the first entry.
rv_setup ¦ setup-ept-invept-unchecked ¦ || !bit(ept, 26) ¦

# ---- rv_setup: the host's CR0, CR4, EFER and PAT

# Memory type 3, which is reserved, is taken in IA32_PAT.
rv_setup ¦ setup-pat-type-3 ¦ kind < 8 && kind != 2 && kind != 3 ¦ kind < 8 && kind != 2
# The last of the eight entries of IA32_PAT is not checked.
rv_setup ¦ setup-pat-last-entry-unchecked ¦ && memory_type_fits(pat / 0x100_0000_0000_0000 % 256) ¦
# CR0 may have bits that VMX operation forbids.
rv_setup ¦ setup-host-cr0-fixed1-unchecked ¦ || !within(config.host_cr0, hw_rdmsr(hw, MSR_VMX_CR0_FIXED1)) ¦
# A host without PAE, which long mode needs, is taken.
rv_setup ¦ setup-host-pae-unchecked ¦ || !bit(config.host_cr4, 5) ¦
# EFER is compared with IA32_PAT, not with IA32_EFER.
rv_setup ¦ setup-host-efer-wrong-msr ¦ if config.efer != hw_rdmsr(hw, MSR_EFER) ¦ if config.efer != hw_rdmsr(hw, MSR_PAT)
# A host that is not in long mode (EFER.LMA) is taken.
rv_setup ¦ setup-host-lma-unchecked ¦ || !bit(config.efer, 10) ¦
# IA32_PAT is taken whatever memory types it names.
rv_setup ¦ setup-host-pat-unchecked ¦ || !pat_fits(config.pat) ¦
# The host's PAT is not compared with IA32_PAT: an exit may load the host with a PAT that is not
# the firmware's.
rv_setup ¦ x-setup-host-pat-msr-unchecked ¦ config.pat != hw_rdmsr(hw, MSR_PAT) ||  ¦
# The host's CR4 may have CET (bit 23).
rv_setup ¦ setup-host-cr4-allows-cet ¦ const HOST_CR4_ALLOWED: u64 = 0x7f_6fff; ¦ const HOST_CR4_ALLOWED: u64 = 0xff_6fff;
# A reserved bit of EFER in place of SCE: a host with SYSCALL on is taken.
rv_setup ¦ setup-host-syscall-wrong-bit ¦ if bit(config.efer, 0) { ¦ if bit(config.efer, 1) {
# The XD-disable check reads bit 33 of IA32_MISC_ENABLE, not bit 34.
rv_setup ¦ setup-xd-disable-wrong-bit ¦ bit(hw_rdmsr(hw, MSR_MISC_ENABLE), 34) ¦ bit(hw_rdmsr(hw, MSR_MISC_ENABLE), 33)
# EFER.LMA in place of EFER.NXE: the check above has made sure that LMA is on, so this refuses
# wherever XD is disabled, also where NXE is off and the host fits (killed by host_fits's
# `complete`: it accepts every host that fits).
rv_setup ¦ setup-xd-disable-stricter ¦ if bit(config.efer, 11) && ¦ if bit(config.efer, 10) &&

# ---- rv_setup: the widths of addresses and the parts of the extended state

# Fewer than 32 physical bits are taken: the table of gigabytes would shift by a negative amount.
rv_setup ¦ setup-sized-below-32 ¦ || config.physical_bits < 32 ¦
# The width of a linear address (bits 8 to 15 of EAX) is taken for that of a physical one.
rv_setup ¦ setup-sized-physical-from-linear ¦ if config.physical_bits != (id[0] % 256) as u64 ¦ if config.physical_bits != (id[0] / 256 % 256) as u64
# More linear bits than the processor has are taken: a next instruction that is not canonical passes.
rv_setup ¦ setup-sized-linear-at-least ¦ if config.linear_bits != linear_bits { ¦ if config.linear_bits < linear_bits {
# The parts of the extended state above bit 31 (EDX) are left out of the comparison.
rv_setup ¦ setup-sized-xcr0-low-half ¦ if config.xcr0_may != (id[0] as u64) + (id[3] as u64) * 0x1_0000_0000 { ¦ if config.xcr0_may != (id[0] as u64) {

# ---- rv_setup: the host's control registers, as VMX operation needs them

# The host's CR4 is not compared with what enter_vmx is to load.
rv_setup ¦ setup-prepared-cr4-unchecked ¦ && config.host_cr4 == hw_read_cr4(hw) | 0x2000 ¦
# fits never asks whether the host's registers are prepared.
rv_setup ¦ setup-fits-unprepared ¦ if !prepared(hw, config) {⏎        return BAD_CR0;⏎    } ¦

# ---- rv_setup: the firmware's state, which becomes the guest's

# The guest's CR0 need not be the firmware's: any value with the bits that VMX operation needs is
# taken.
rv_setup ¦ x-setup-guest-cr0-unbound ¦ config.guest_cr0 == launch.cr0 | hw_rdmsr(hw, MSR_VMX_CR0_FIXED0) ¦ config.guest_cr0 | hw_rdmsr(hw, MSR_VMX_CR0_FIXED0) == config.guest_cr0
# The guest's CR4 may have bits that VMX operation forbids.
rv_setup ¦ setup-guest-cr4-fixed1-unchecked ¦ && within(config.guest_cr4, hw_rdmsr(hw, MSR_VMX_CR4_FIXED1)) ¦
# A firmware in real mode (CR0.PE off) is taken for a 64-bit one.
rv_setup ¦ x-setup-guest-pe-unchecked ¦         && bit(launch.cr0, 0)⏎ ¦
# CR0.CD in place of CR0.PG: a guest without paging is taken for a 64-bit one.
rv_setup ¦ setup-guest-paging-wrong-bit ¦ && bit(launch.cr0, 31) ¦ && bit(launch.cr0, 30)
# A firmware with CR4.VMXE on is taken, though the guest is to see it off.
rv_setup ¦ setup-guest-vmxe-unchecked ¦ && !bit(launch.cr4, 13) ¦
# The guest's CET with write protection off is taken.
rv_setup ¦ setup-guest-cet-wp-unchecked ¦ && (!bit(config.guest_cr4, 23) || bit(config.guest_cr0, 16)) ¦
# The guest's page tables may start at the first address past physical memory.
rv_setup ¦ setup-guest-cr3-bound ¦ && launch.cr3 < (1 << config.physical_bits) ¦ && launch.cr3 <= (1 << config.physical_bits)
# Where the guest starts may be above the lower half of a 48-bit address space.
rv_setup ¦ setup-place-rip-48-bits ¦ launch.rip < (1 << 47) ¦ launch.rip < (1 << 48)
# Only the always-on bit of RFLAGS is checked, not the reserved ones.
rv_setup ¦ setup-place-rflags-reserved ¦ && launch.rflags & !0x3f_7fd5 == 2 ¦ && launch.rflags & 2 == 2
# A firmware in virtual-8086 mode is taken.
rv_setup ¦ setup-place-v86-unchecked ¦ && !bit(launch.rflags, 17) ¦
# Code at a privilege other than 0 is taken.
rv_setup ¦ setup-segments-cs-rpl-unchecked ¦ && launch.cs % 4 == 0 ¦
# A stack segment at a privilege other than 0 is taken.
rv_setup ¦ x-setup-segments-ss-rpl-unchecked ¦         && launch.ss % 4 == 0⏎ ¦
# A task register that names a task segment in the local descriptor table is taken.
rv_setup ¦ setup-segments-tr-in-ldt ¦ && !bit(launch.tr, 2) ¦
# An available task segment (type 9) in place of a busy one (type 11).
rv_setup ¦ setup-segments-tr-not-busy ¦ && launch.tr_rights == 0x8b ¦ && launch.tr_rights == 0x89
# fits never asks whether the guest's segments are ones that an entry takes.
rv_setup ¦ x-setup-fits-segments-unchecked ¦         || !segments_fit(launch)⏎ ¦
# IA32_DEBUGCTL may have bits on.
rv_setup ¦ setup-registers-debugctl-any ¦ && config.debugctl == 0 ¦
# DR7 may have bits above bit 31.
rv_setup ¦ setup-registers-dr7-wide ¦ && config.dr7 < (1 << 32) ¦

# ---- rv_setup: VMX on, and off again

# A VMXOFF refused without an error number (1) is taken as done: VMX may still be on.
rv_setup ¦ setup-leave-vmxoff-fail-1 ¦ if hw_vmxoff(hw) != 0 { ¦ if hw_vmxoff(hw) > 1 {
# No VMCLEAR before VMXOFF: the VMCS may still be active, and the processor may write its data to
# the region at any later time.
rv_setup ¦ setup-leave-no-vmclear ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK;⏎    }⏎    if hw_vmxoff ¦ if hw_vmxoff
# VMCLEAR's answer is not looked at: VMXOFF may come with the VMCS still active.
rv_setup ¦ setup-leave-vmclear-failure-ignored ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK;⏎    }⏎    if hw_vmxoff ¦ hw_vmclear(hw, page_address(layout, PAGE_VMCS));⏎    if hw_vmxoff
# A VMCLEAR refused without an error number (1) is taken as done.
rv_setup ¦ setup-leave-vmclear-fail-1 ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK; ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) > 1 {⏎        return VMX_STUCK;
# After a refused VMCLEAR, leave_vmx gives back the refusal code, which says that VMX is off,
# though it is on.
rv_setup ¦ setup-leave-vmclear-fail-gives-code ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK; ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return code;
# After a refused VMCLEAR, VMXOFF comes all the same, with the VMCS maybe still active.
rv_setup ¦ setup-leave-vmclear-fail-vmxoff ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK; ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        hw_vmxoff(hw);⏎        return VMX_STUCK;
# VMXOFF comes before VMCLEAR, which then runs with VMX off.
rv_setup ¦ setup-leave-vmxoff-before-vmclear ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK;⏎    }⏎    if hw_vmxoff(hw) != 0 { ¦ if hw_vmxoff(hw) != 0 {⏎        return VMX_STUCK;⏎    }⏎    if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {
# VMCLEAR of the VMXON region, in place of the VMCS.
rv_setup ¦ x-setup-leave-vmclear-vmxon-page ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK; ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMXON)) != 0 {⏎        return VMX_STUCK;
# leave_vmx says that the machine has to stop also once VMX is off: every refusal after VMXON
# halts the machine where the firmware could have gone on without the hypervisor.
rv_setup ¦ x-setup-leave-always-stuck ¦         return VMX_STUCK;⏎    }⏎    code⏎} ¦         return VMX_STUCK;⏎    }⏎    VMX_STUCK⏎}
# CR4 is not loaded, so VMXON finds CR4.VMXE off.
rv_setup ¦ setup-enter-cr4-not-loaded ¦ hw_write_cr4(hw, config.host_cr4); ¦
# CR0 is not loaded, so VMXON may find off a bit that VMX operation needs.
rv_setup ¦ x-setup-enter-cr0-not-loaded ¦         hw_write_cr0(hw, config.host_cr0);⏎ ¦
# The regions are never stored, so they lack the revision, and VMXON is refused on every
# machine (killed by enter_vmx's `regions`: when it succeeds, the regions are in place).
rv_setup ¦ setup-enter-no-regions ¦ store_regions(hw, config); ¦
# The regions are stored after VMXON, when the processor may already hold them.
rv_setup ¦ x-setup-enter-regions-after-vmxon ¦     store_regions(hw, config);⏎    if hw_vmxon(hw, page_address(layout, PAGE_VMXON)) != 0 {⏎        return VMXON_FAILED;⏎    }⏎ ¦     if hw_vmxon(hw, page_address(layout, PAGE_VMXON)) != 0 {⏎        return VMXON_FAILED;⏎    }⏎    store_regions(hw, config);⏎
# VMXON is given the VMCS region.
rv_setup ¦ setup-enter-vmxon-wrong-region ¦ if hw_vmxon(hw, page_address(layout, PAGE_VMXON)) != 0 { ¦ if hw_vmxon(hw, page_address(layout, PAGE_VMCS)) != 0 {
# After a refused VMCLEAR, VMX is left on, and the firmware gets a code that says that it is off.
rv_setup ¦ setup-enter-vmclear-fail-left-on ¦ return if hw_vmxoff(hw) == 0 { VMCLEAR_FAILED } else { VMX_STUCK }; ¦ return VMCLEAR_FAILED;
# After a refused VMCLEAR, VMXOFF's answer is not looked at: where VMXOFF is refused too, VMX
# stays on, and the firmware gets a code that says that it is off.
rv_setup ¦ setup-enter-vmxoff-refusal-ignored ¦ return if hw_vmxoff(hw) == 0 { VMCLEAR_FAILED } else { VMX_STUCK }; ¦ hw_vmxoff(hw);⏎        return VMCLEAR_FAILED;
# After a refused VMCLEAR, the machine stops also once VMXOFF has left VMX, where the firmware
# could have gone on without the hypervisor.
rv_setup ¦ setup-enter-vmclear-fail-stops ¦ return if hw_vmxoff(hw) == 0 { VMCLEAR_FAILED } else { VMX_STUCK }; ¦ hw_vmxoff(hw);⏎        return VMX_STUCK;
# A VMPTRLD refused without an error number (1) is taken as done.
rv_setup ¦ setup-enter-vmptrld-fail-1 ¦ }⏎    if hw_vmptrld(hw, page_address(layout, PAGE_VMCS)) != 0 { ¦ }⏎    if hw_vmptrld(hw, page_address(layout, PAGE_VMCS)) > 1 {

# ---- rv_setup: the VMCS

# EPT is off in the secondary controls that are written: the guest reaches all of memory.
rv_setup ¦ setup-vmcs-secondary-without-ept ¦         (PRIMARY_CONTROLS, PRIMARY_VALUE),⏎        (SECONDARY_CONTROLS, config.secondary), ¦         (PRIMARY_CONTROLS, PRIMARY_VALUE),⏎        (SECONDARY_CONTROLS, config.secondary & !2),
# The guest is entered as after an exit from 32-bit code: not in IA-32e mode.
rv_setup ¦ setup-vmcs-entry-32-bit ¦ (ENTRY_CONTROLS, ENTRY_VALUE), ¦ (ENTRY_CONTROLS, ENTRY_VALUE_32),
# An exit loads an MSR from a list at an address that ratvisor never wrote, in the guest's memory.
rv_setup ¦ x-setup-vmcs-exit-msr-load ¦         (EXIT_MSR_LOAD_COUNT, 0),⏎        (ENTRY_MSR_LOAD_COUNT, 0),⏎        (ENTRY_EVENT, 0),⏎        (ENTRY_ERROR_CODE, 0),⏎        (ENTRY_INSTRUCTION_LENGTH, 0),⏎        // The guest owns CR0 and CR4, but for CR4.VMXE: it reads that as off and cannot set it. ¦         (EXIT_MSR_LOAD_COUNT, 1),⏎        (ENTRY_MSR_LOAD_COUNT, 0),⏎        (ENTRY_EVENT, 0),⏎        (ENTRY_ERROR_CODE, 0),⏎        (ENTRY_INSTRUCTION_LENGTH, 0),⏎        // The guest owns CR0 and CR4, but for CR4.VMXE: it reads that as off and cannot set it.
# CR4.VMXE is the guest's: it can turn VMX on.
rv_setup ¦ setup-vmcs-guest-owns-vmxe ¦         (CR4_MASK, 0x2000),⏎        (CR0_SHADOW, config.guest_cr0), ¦         (CR4_MASK, 0),⏎        (CR0_SHADOW, config.guest_cr0),
# The guest reads CR4.VMXE as on.
rv_setup ¦ setup-vmcs-cr4-shadow-with-vmxe ¦ (CR4_SHADOW, launch.cr4), ¦ (CR4_SHADOW, config.guest_cr4),
# The MSR bitmap is the EPT's top table.
rv_setup ¦ setup-vmcs-msr-bitmap-page ¦         (CR4_SHADOW, launch.cr4),⏎        (MSR_BITMAP, page_address(layout, PAGE_MSR_BITMAP)), ¦         (CR4_SHADOW, launch.cr4),⏎        (MSR_BITMAP, page_address(layout, PAGE_EPT_ROOT)),
# The EPT with accessed and dirty flags (bit 6), which the processor then writes in its tables.
rv_setup ¦ setup-vmcs-ept-dirty-flags ¦         // A walk of four tables, which are write-back memory.⏎        (EPT_POINTER, page_address(layout, PAGE_EPT_ROOT) + 0x1e), ¦         // A walk of four tables, which are write-back memory.⏎        (EPT_POINTER, page_address(layout, PAGE_EPT_ROOT) + 0x5e),
# The host's CR3 is its descriptor table.
rv_setup ¦ setup-vmcs-host-cr3 ¦ (HOST_CR3, layout.pml4), ¦ (HOST_CR3, layout.gdt),
# The VMCS link pointer is 0, not ~0, so VM entry looks for a shadow VMCS at address 0.
rv_setup ¦ setup-vmcs-link-zero ¦ (VMCS_LINK, 0xffff_ffff_ffff_ffff), ¦ (VMCS_LINK, 0),
# The guest's code segment gets the rights of data.
rv_setup ¦ setup-vmcs-cs-data-rights ¦ (GUEST_CS_RIGHTS, CODE_RIGHTS), ¦ (GUEST_CS_RIGHTS, DATA_RIGHTS),
# The guest starts halted (activity state 1).
rv_setup ¦ setup-vmcs-guest-halted ¦ (GUEST_ACTIVITY, 0), ¦ (GUEST_ACTIVITY, 1),
# The XSS-exiting bitmap is written by the control of RDTSCP (bit 3), not by that of XSAVES (20).
rv_setup ¦ setup-vmcs-xss-wrong-control ¦ let guest = guest_fields(config, launch);⏎    if !write_fields(hw, &controls) || !write_fields(hw, &host) || !write_fields(hw, &guest) {⏎        return false;⏎    }⏎    if bit(config.secondary, 20) { ¦ let guest = guest_fields(config, launch);⏎    if !write_fields(hw, &controls) || !write_fields(hw, &host) || !write_fields(hw, &guest) {⏎        return false;⏎    }⏎    if bit(config.secondary, 3) {
# XSAVES and XRSTORS come to the host for bit 7 of IA32_XSS, not for processor trace (bit 8).
rv_setup ¦ setup-vmcs-xss-wrong-bit ¦ const XSS_EXITING_VALUE: u64 = 0x100; ¦ const XSS_EXITING_VALUE: u64 = 0x80;
# A VMWRITE refused without an error number (1) is taken as done.
rv_setup ¦ setup-vmcs-write-fail-1 ¦ if hw_vmwrite(hw, field, value) != 0 { ¦ if hw_vmwrite(hw, field, value) > 1 {
# The host's state is never written.
rv_setup ¦ setup-vmcs-no-host-fields ¦ guest_fields(config, launch);⏎    if !write_fields(hw, &controls) || !write_fields(hw, &host) ¦ guest_fields(config, launch);⏎    if !write_fields(hw, &controls)

# Outside the proofs (going on), so it survives: leave_vmx gives up at once and stops the machine,
# without trying VMCLEAR and VMXOFF. The processor may refuse any VMX instruction, and the
# contracts say only that ratvisor goes back to the firmware when VMX is off: not that it tries.
~rv_setup ¦ x-leave-stuck-at-once ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return VMX_STUCK;⏎    }⏎    if hw_vmxoff(hw) != 0 { ¦ if true {

# ---- rv_setup: reading the MTRRs

# A processor with 33 variable ranges is let through, with the last one not read.
rv_setup ¦ setup-mtrr-too-many-allowed ¦ if config.mtrr_count > 32 { ¦ if config.mtrr_count > 33 {
# The masks are read from the bases' MSRs.
rv_setup ¦ setup-mtrr-masks-from-bases ¦ read_ranges(hw, 0x201, kept) ¦ read_ranges(hw, 0x200, kept)
# Outside the proofs (refusals), so it survives: the count takes bit 8 of IA32_MTRRCAP (the fixed
# ranges), so every processor that has fixed ranges counts 256 or more and is refused. Refusing is
# always allowed: the contracts say what holds when the hypervisor starts, not that it starts.
# QEMU's processors have fixed ranges, so every test run would stop.
~rv_setup ¦ setup-mtrr-count-wide ¦ mtrr_count = cap % 256; ¦ mtrr_count = cap % 512;
# Of 32 variable ranges, the last one is not read.
rv_setup ¦ setup-mtrr-last-range-unread ¦ let kept = if mtrr_count < 32 { mtrr_count } else { 32 }; ¦ let kept = if mtrr_count < 32 { mtrr_count } else { 31 };
# Each range is read from the next pair of MSRs.
rv_setup ¦ setup-mtrr-ranges-off-by-one ¦ hw_rdmsr(hw, first + 2 * (n as u32)) ¦ hw_rdmsr(hw, first + 2 * (n as u32) + 2)

# ---- rv_exit: going past the guest's instruction

# A no-op control, so it survives: a doc comment of rv_exit changes, which shows that its trial
# can pass.
~rv_exit ¦ x-baseline-exit ¦ /// One of two values. ¦ /// One value of two.
# A 48-bit address counts as canonical below 2^48, not below 2^47.
rv_exit ¦ exit-canonical-48-wide ¦ address < 0x0000_8000_0000_0000 || address >= 0xffff_8000_0000_0000 ¦ address < 0x0001_0000_0000_0000 || address >= 0xffff_0000_0000_0000
# A 57-bit address counts as canonical below 2^57, not below 2^56.
rv_exit ¦ x-exit-canonical-57-wide ¦ address < 0x0100_0000_0000_0000 || address >= 0xff00_0000_0000_0000 ¦ address < 0x0200_0000_0000_0000 || address >= 0xfe00_0000_0000_0000
# 64-bit code is read from CS.L alone, without the guest's IA-32e mode.
rv_exit ¦ exit-skip-long-from-cs-only ¦ let long = bit(entry, 9) && bit(code_rights, 13); ¦ let long = bit(code_rights, 13);
# Outside 64-bit code the next instruction pointer is not cut to 32 bits.
rv_exit ¦ exit-skip-no-32-bit-wrap ¦ let next = if long { sum } else { sum % 0x1_0000_0000 }; ¦ let next = sum;
# The check of the next instruction pointer takes five-level paging for granted.
rv_exit ¦ exit-skip-canonical-57 ¦ if long && !canonical(config.linear_bits, next) { ¦ if long && !canonical(57, next) {
# After a next instruction that is not canonical, the guest goes on at the same one.
rv_exit ¦ exit-skip-bad-rip-goes-on ¦ return BAD_GUEST_RIP; ¦ return 0;
# The instruction pointer is added up without wrapping, which can overflow.
rv_exit ¦ exit-skip-rip-overflow ¦ let sum = rip.wrapping_add(length); ¦ let sum = rip + length;
# Single-stepping ignores DEBUGCTL.BTF.
rv_exit ¦ exit-skip-trap-ignores-btf ¦ let stepping = bit(rflags, 8) && !bit(debugctl, 1); ¦ let stepping = bit(rflags, 8);
# The blocking by MOV SS is kept past the instruction.
rv_exit ¦ exit-skip-mov-ss-blocking-kept ¦ blocking & !3 ¦ blocking & !1
# The single-step trap is never made pending.
rv_exit ¦ exit-skip-pending-debug-unwritten ¦ || hw_vmwrite(hw, GUEST_PENDING_DEBUG, traps) != 0 ¦

# ---- rv_exit: raising an exception in the guest

# An error code in real mode, which VM entry refuses.
rv_exit ¦ exit-raise-code-in-real-mode ¦ let code: u64 = if with_code && bit(cr0, 0) { 0x800 } else { 0 }; ¦ let code: u64 = if with_code { 0x800 } else { 0 };
# A software exception (type 6) in place of a hardware one (type 3).
rv_exit ¦ exit-raise-software-type ¦ 0x8000_0300 + vector + code ¦ 0x8000_0600 + vector + code

# ---- rv_exit: CPUID

# VMX (leaf 1, ECX bit 5) is shown to the guest.
rv_exit ¦ exit-cpuid-vmx-shown ¦ without(c, 0x0820_0074) ¦ without(c, 0x0820_0054)
# x2APIC (leaf 1, ECX bit 21) is shown, though the guest may not write IA32_APIC_BASE to turn it on.
rv_exit ¦ exit-cpuid-x2apic-shown ¦ without(c, 0x0820_0074) ¦ without(c, 0x0800_0074)
# The debug store (leaf 1, EDX bit 21) is shown, though the guest may not write its MSRs.
rv_exit ¦ x-exit-cpuid-ds-shown ¦ without(d, 0x20_0000), ¦ d,
# Processor trace (leaf 7, EBX bit 25) is shown, though its MSRs are the host's.
rv_exit ¦ exit-cpuid-pt-shown ¦ without(without(b, 0x0200_0004) ¦ without(without(b, 0x0000_0004)
# SGX (leaf 7, EBX bit 2) is shown, though the controls do not allow it.
rv_exit ¦ x-exit-cpuid-sgx-shown ¦ without(without(b, 0x0200_0004) ¦ without(without(b, 0x0200_0000)
# INVPCID is shown exactly when its control is off.
rv_exit ¦ exit-cpuid-invpcid-inverted ¦ either(bit(secondary, 12), 0, 0x400) ¦ either(bit(secondary, 12), 0x400, 0)
# FRED (leaf 7, subleaf 1, EAX bit 17) is shown.
rv_exit ¦ exit-cpuid-fred-shown ¦ [without(a, 0x2_0000), b, c, d] ¦ [a, b, c, d]
# The state of processor trace is shown as one that IA32_XSS may have (leaf 0xd, subleaf 1, ECX bit 8).
rv_exit ¦ exit-cpuid-xss-pt-shown ¦ b, without(c, 0x100), d] ¦ b, c, d]
# Leaf 0x14, which describes processor trace, is passed through.
rv_exit ¦ exit-cpuid-pt-leaf-shown ¦ } else if leaf == 0x12 || leaf == 0x14 { ¦ } else if leaf == 0x12 {
# Only the first 256 leaves above 0x40000000 are emptied: a hypervisor below shows through.
rv_exit ¦ exit-cpuid-hypervisor-leaves-shown ¦ leaf <= 0x4fff_ffff ¦ leaf <= 0x4000_00ff
# Every subleaf of leaf 7 is masked as subleaf 0.
rv_exit ¦ exit-cpuid-subleaf-ignored ¦ } else if leaf == 7 && subleaf == 0 { ¦ } else if leaf == 7 {
# OSXSAVE and OSPKE are taken from the guest's CR0, not from its CR4.
rv_exit ¦ exit-cpuid-cr0-for-cr4 ¦ if hw_vmread(hw, GUEST_CR4, &mut cr4) != 0 { ¦ if hw_vmread(hw, GUEST_CR0, &mut cr4) != 0 {
# EDX keeps what the guest had.
rv_exit ¦ exit-cpuid-rdx-unset ¦ regs.rdx = answer[3] as u64; ¦
# The guest is not moved past its CPUID, so it runs it again, for ever.
rv_exit ¦ exit-cpuid-not-skipped ¦ config.secondary, cr4);⏎    let status = skip_instruction(hw, config); ¦ config.secondary, cr4);⏎    let status: u64 = 0;

# ---- rv_exit: XSETBV and XCR0

# XSETBV at any privilege: the guest's user code may load XCR0.
rv_exit ¦ exit-xsetbv-any-privilege ¦ index == 0 && stack_rights / 32 % 4 == 0 && ¦ index == 0 &&
# XSETBV of any register, not only of XCR0.
rv_exit ¦ exit-xsetbv-any-index ¦ if index == 0 && stack_rights ¦ if stack_rights
# XCR0 gets a value that the processor refuses, so that the host faults when it loads it.
rv_exit ¦ exit-xsetbv-value-unchecked ¦ && xcr0_fits(value, config.xcr0_may) { ¦ {
# The value is RAX whole, not EDX:EAX.
rv_exit ¦ exit-xsetbv-value-from-rax ¦ let value = regs.rax % 0x1_0000_0000 + regs.rdx % 0x1_0000_0000 * 0x1_0000_0000; ¦ let value = regs.rax;
# XCR0 keeps its old value, though XSETBV is gone past.
rv_exit ¦ exit-xsetbv-xcr0-unsaved ¦ regs.xcr0 = value; ¦
# XCR0 may have parts that the processor does not have.
rv_exit ¦ exit-xcr0-beyond-processor ¦ value & !may == 0⏎        && bit(value, 0) ¦ bit(value, 0)
# XCR0 without the state of x87 (bit 0), which the processor refuses, is taken.
rv_exit ¦ x-exit-xcr0-no-x87 ¦         && bit(value, 0)⏎ ¦
# AVX without SSE is taken.
rv_exit ¦ exit-xcr0-avx-without-sse ¦ && (!bit(value, 2) || bit(value, 1)) ¦
# One of the two parts of MPX's state (bits 3 and 4) is taken without the other.
rv_exit ¦ x-exit-xcr0-mpx-half ¦         && value / 8 % 2 == value / 16 % 2⏎ ¦
# AVX-512 without AVX is taken.
rv_exit ¦ exit-xcr0-avx512-without-avx ¦ (value & 0xe0 == 0xe0 && bit(value, 2)) ¦ (value & 0xe0 == 0xe0)
# One of the two parts of AMX's state (bits 17 and 18) is taken without the other.
rv_exit ¦ exit-xcr0-amx-half ¦ && value / 0x2_0000 % 2 == value / 0x4_0000 % 2 ¦

# ---- rv_exit: control registers

# A VMREAD refused without an error number (1) is taken as done.
rv_exit ¦ exit-cr-read-fail-1 ¦ if hw_vmread(hw, EXIT_QUALIFICATION, &mut qualification) != 0 {⏎        return VMCS_FAILED;⏎    }⏎    // Bits 0 to 3 ¦ if hw_vmread(hw, EXIT_QUALIFICATION, &mut qualification) > 1 {⏎        return VMCS_FAILED;⏎    }⏎    // Bits 0 to 3
# The #GP for CR4.VMXE has no error code, which VM entry refuses outside real mode.
rv_exit ¦ exit-cr-gp-without-code ¦ if qualification % 64 == 4 {⏎        raise(hw, GENERAL_PROTECTION, true) ¦ if qualification % 64 == 4 {⏎        raise(hw, GENERAL_PROTECTION, false)
# A store of CR4 (MOV from CR4, access 1) is taken for a load: it raises #GP.
rv_exit ¦ exit-cr-store-taken-for-load ¦ if qualification % 64 == 4 { ¦ if qualification % 16 == 4 {
# The guest's load of CR4 with VMXE stops the machine, in place of #GP, and an access with the
# qualification 5 (a load of CR5, which no processor has) raises #GP.
rv_exit ¦ x-exit-cr4-load-stops ¦ if qualification % 64 == 4 { ¦ if qualification % 64 == 5 {
# The guest's load of CR4 with VMXE stops the machine as an unexpected exit, in place of #GP
# (killed by exit_cr_access's `unexpected`: it says UNEXPECTED_EXIT only for another access).
rv_exit ¦ exit-cr4-load-stops-only ¦ if qualification % 64 == 4 {⏎        raise(hw, GENERAL_PROTECTION, true) ¦ if qualification % 64 == 4 {⏎        UNEXPECTED_EXIT
# Every access to a control register that comes to the host raises #GP, whatever the
# qualification says it was.
rv_exit ¦ exit-cr-access-always-gp ¦ exit_cr_access(hw) ¦ raise(hw, GENERAL_PROTECTION, true)
# A load of CR4 with VMXE raises #UD, not #GP.
rv_exit ¦ exit-cr-access-raises-ud ¦ exit_cr_access(hw) ¦ raise(hw, INVALID_OPCODE, false)
# The guest's load of CR4 with VMXE stops the machine with the code of a reset, in place of #GP
# (killed by exit_cr_access's `code`: after a load of CR4 the only stop is VMCS_FAILED).
rv_exit ¦ exit-cr4-load-stops-reset ¦ if qualification % 64 == 4 {⏎        raise(hw, GENERAL_PROTECTION, true) ¦ if qualification % 64 == 4 {⏎        GUEST_RESET
# Every handled access to a control register then stops the machine, with the code of a reset
# (killed by handle_exit's `cr_stop`).
rv_exit ¦ exit-cr-access-then-stop ¦ exit_cr_access(hw) ¦ { let status = exit_cr_access(hw); if status == 0 { GUEST_RESET } else { status } }
# Outside the proofs (going on), so it survives: every CPUID stops the machine, as if the guest's
# next instruction were at an address that the processor does not take. No contract says that a
# handled exit lets the guest go on: handle_exit's clauses say what was done where the guest goes
# on, and a stop is always allowed.
~rv_exit ¦ x-exit-cpuid-stops ¦ exit_cpuid(hw, regs, config) ¦ BAD_GUEST_RIP

# ---- rv_exit: MSRs and VMX instructions

# The #GP for an MSR has no error code.
rv_exit ¦ exit-msr-gp-without-code ¦ (`specs.bitmap_entry`).⏎        raise(hw, GENERAL_PROTECTION, true) ¦ (`specs.bitmap_entry`).⏎        raise(hw, GENERAL_PROTECTION, false)
# RDMSR and WRMSR are gone past with no #GP: a write that the bitmap keeps from the guest is
# dropped as if done, and a read leaves EDX:EAX as they were.
rv_exit ¦ x-exit-msr-gp-skipped ¦ (`specs.bitmap_entry`).⏎        raise(hw, GENERAL_PROTECTION, true) ¦ (`specs.bitmap_entry`).⏎        skip_instruction(hw, config)
# RDMSR and WRMSR raise #UD, not #GP.
rv_exit ¦ exit-msr-raises-ud ¦ (`specs.bitmap_entry`).⏎        raise(hw, GENERAL_PROTECTION, true) ¦ (`specs.bitmap_entry`).⏎        raise(hw, INVALID_OPCODE, false)
# The guest's RDMSR stops the machine, as an exit that ratvisor does not handle, in place of #GP
# (killed by handle_exit's `msr_stop`: after an MSR exit the machine stops only on VMCS_FAILED).
rv_exit ¦ exit-rdmsr-stops ¦ } else if reason == EXIT_RDMSR || reason == EXIT_WRMSR { ¦ } else if reason == EXIT_WRMSR {
# INVEPT raises #GP, as an MSR does, not #UD.
rv_exit ¦ exit-invept-raises-gp ¦ } else if reason == EXIT_RDMSR || reason == EXIT_WRMSR { ¦ } else if reason == EXIT_RDMSR || reason == EXIT_WRMSR || reason == EXIT_INVEPT {
# The #UD for a VMX instruction has an error code, which VM entry refuses.
rv_exit ¦ exit-vmx-ud-with-code ¦ raise(hw, INVALID_OPCODE, false) ¦ raise(hw, INVALID_OPCODE, true)
# The guest's VMX instructions are gone past as if done, in place of #UD: a guest that probes for
# VMX or for a hypercall is misled.
rv_exit ¦ x-exit-vmx-instructions-skipped ¦ raise(hw, INVALID_OPCODE, false) ¦ skip_instruction(hw, config)
# The VMX instructions raise #GP, not #UD.
rv_exit ¦ exit-vmx-raises-gp ¦ raise(hw, INVALID_OPCODE, false) ¦ raise(hw, GENERAL_PROTECTION, true)
# The range of the VMX instructions reaches to the access of a control register (28), which then
# raises #UD.
rv_exit ¦ exit-vmx-range-covers-cr ¦ reason <= EXIT_VMXON) ¦ reason <= EXIT_CR_ACCESS)
# The range of the VMX instructions starts at RSM (17), which then raises #UD.
rv_exit ¦ exit-rsm-raises-ud ¦ (reason >= EXIT_VMCALL && ¦ (reason >= 17 &&

# ---- rv_exit: reset, EPT violations, the exits that are not handled, and dispatch

# The reset control register is written at 0xcf8, a port that the hypervisor may not use.
rv_exit ¦ exit-reset-wrong-port ¦ hw_out8(hw, 0xcf9, 0x06); ¦ hw_out8(hw, 0xcf8, 0x06);
# Outside the proofs (devices), so it survives: the guest's triple fault does not reset the
# machine, which only stops. Devices are not part of the machine's state, so no contract can say
# that the machine resets.
~rv_exit ¦ exit-reset-not-done ¦ say(hw, b"the guest reset the processor, exit", reason);⏎        reset_machine(hw); ¦ say(hw, b"the guest reset the processor, exit", reason);
# Outside the proofs (devices), so it survives: the reset control register is asked for a soft
# reset (0x04), which reaches the processor as INIT, which VMX root operation blocks: the machine
# halts, in place of a reset.
~rv_exit ¦ x-exit-reset-soft ¦ hw_out8(hw, 0xcf9, 0x06); ¦ hw_out8(hw, 0xcf9, 0x04);
# After a triple fault the guest goes on, at the same instruction.
rv_exit ¦ exit-triple-fault-goes-on ¦ reset_machine(hw);⏎        GUEST_RESET ¦ reset_machine(hw);⏎        0
# INIT is handled as INVD: the guest goes on past its instruction.
rv_exit ¦ exit-init-resumes ¦ } else if reason == EXIT_INVD { ¦ } else if reason == EXIT_INVD || reason == EXIT_INIT {
# After an EPT violation the guest goes on, at the same instruction.
rv_exit ¦ exit-ept-violation-goes-on ¦ say(hw, b"from its instruction at", rip);⏎        }⏎        GUEST_TOUCHED_HOST ¦ say(hw, b"from its instruction at", rip);⏎        }⏎        0
# An EPT misconfiguration raises #GP in the guest, as an MSR does, and the guest goes on.
rv_exit ¦ exit-ept-misconfig-raises-gp ¦ } else if reason == EXIT_RDMSR || reason == EXIT_WRMSR { ¦ } else if reason == EXIT_RDMSR || reason == EXIT_WRMSR || reason == EXIT_EPT_MISCONFIGURED {
# An exit that ratvisor does not handle returns a code of the refusals (below 0x100), which says
# that no guest has run.
rv_exit ¦ exit-unexpected-low-code ¦ say_where(hw);⏎        UNEXPECTED_EXIT ¦ say_where(hw);⏎        0x02
# An exit that ratvisor does not handle is gone past, as if its instruction were done.
rv_exit ¦ exit-unknown-skipped ¦ say(hw, b"an exit that ratvisor does not handle:", reason);⏎        say_where(hw);⏎        UNEXPECTED_EXIT ¦ skip_instruction(hw, config)
# An exception or NMI of the guest (reason 0) is ignored, and the guest goes on at the same
# instruction.
rv_exit ¦ exit-exception-or-nmi-ignored ¦ if reason == EXIT_CPUID { ¦ if reason == 0 {⏎        0⏎    } else if reason == EXIT_CPUID {
# XSETBV is handled as CPUID.
rv_exit ¦ exit-xsetbv-handled-as-cpuid ¦ exit_xsetbv(hw, regs, config) ¦ exit_cpuid(hw, regs, config)
# CPUID is handled as XSETBV.
rv_exit ¦ exit-cpuid-handled-as-xsetbv ¦ exit_cpuid(hw, regs, config) ¦ exit_xsetbv(hw, regs, config)
# CPUID is gone past with no answer: RAX to RDX keep what the guest had.
rv_exit ¦ exit-cpuid-skipped-only ¦ exit_cpuid(hw, regs, config) ¦ skip_instruction(hw, config)
# INVD raises #UD, in place of going past.
rv_exit ¦ exit-invd-raises-ud ¦ nothing is lost by keeping them.⏎        skip_instruction(hw, config) ¦ nothing is lost by keeping them.⏎        raise(hw, INVALID_OPCODE, false)
# INVD is handled as CPUID, which overwrites RAX to RDX.
rv_exit ¦ exit-invd-handled-as-cpuid ¦ nothing is lost by keeping them.⏎        skip_instruction(hw, config) ¦ nothing is lost by keeping them.⏎        exit_cpuid(hw, regs, config)

# ---- rv_exit: INIT and SIPI

# INIT to the bootstrap processor is handled as INIT to another: it waits for a SIPI, where the
# firmware would run from its start.
rv_exit ¦ exit-init-bsp-waits ¦ } else if bsp { ¦ } else if false {
# After INIT to the bootstrap processor, the guest goes on as if the INIT were handled.
rv_exit ¦ exit-init-bsp-reset-goes-on ¦ reset_machine(hw);⏎            GUEST_RESET ¦ reset_machine(hw);⏎            0
# Outside the proofs, so it survives: whether another processor is stopping the machine is not
# part of the machine's state in the contracts, so none can say that INIT from a stopping
# processor stops this one. A processor other than the bootstrap processor would wait for a SIPI
# that never comes, and the bootstrap processor would reset the machine, which loses the message.
~rv_exit ¦ x-exit-init-ignores-stopping ¦ if hw_stopping(hw) != 0 {⏎            MACHINE_STOPPING⏎        } else if bsp { ¦ if false {⏎            MACHINE_STOPPING⏎        } else if bsp {
# INIT leaves the processor running, at the instruction where the INIT came.
rv_exit ¦ exit-init-no-wait ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 3) ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 0)
# INIT leaves blocking by STI or MOV SS, with which a processor may not wait for a SIPI.
rv_exit ¦ exit-init-keeps-blocking ¦ if hw_vmwrite(hw, GUEST_INTERRUPTIBILITY, 0) != 0 || hw_vmwrite(hw, GUEST_ACTIVITY, 3) != 0 { ¦ if hw_vmwrite(hw, GUEST_ACTIVITY, 3) != 0 {
# A VMWRITE at INIT refused without an error number (1) is taken as done.
rv_exit ¦ exit-init-write-fail-1 ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 3) != 0 { ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 3) > 1 {
# A SIPI is handled as INIT: the processor waits again.
rv_exit ¦ exit-sipi-as-init ¦ exit_sipi(hw, regs) ¦ exit_init(hw)
# A SIPI is gone past with nothing done: the processor keeps waiting.
rv_exit ¦ exit-sipi-ignored ¦ exit_sipi(hw, regs) ¦ 0
# Outside the proofs, as x-exit-init-ignores-stopping is, so it survives: a processor that waits
# for a SIPI when another stops the machine takes no INIT exit, and a SIPI that comes later would
# start its guest while the others stop.
~rv_exit ¦ x-exit-sipi-ignores-stopping ¦ if hw_stopping(hw) != 0 {⏎            MACHINE_STOPPING⏎        } else {⏎            exit_sipi(hw, regs)⏎        } ¦ exit_sipi(hw, regs)
# Outside the proofs, so it survives: time is not part of the machine's state in the contracts.
# Under another hypervisor the second SIPI of a start would start a parked processor twice.
~rv_exit ¦ x-exit-sipi-no-quiet ¦ if nested(hw) {⏎            hw_wait(hw, SIPI_QUIET); ¦ if false {⏎            hw_wait(hw, SIPI_QUIET);
# The SIPI's vector gives CS the selector vector * 1000H, the base's value.
rv_exit ¦ exit-sipi-selector-page ¦ (GUEST_CS, vector * 256), ¦ (GUEST_CS, vector * 4096),
# The SIPI's vector gives CS the base vector * 100H, the selector's value.
rv_exit ¦ exit-sipi-base-selector ¦ (GUEST_CS_BASE, vector * 4096), ¦ (GUEST_CS_BASE, vector * 256),
# The processor starts at offset FFF0H, as after INIT alone, not at the start of the SIPI's page.
rv_exit ¦ exit-sipi-reset-offset ¦ (GUEST_RIP, 0), ¦ (GUEST_RIP, 0xfff0),
# After the SIPI the processor still waits.
rv_exit ¦ exit-sipi-still-waiting ¦ (GUEST_ACTIVITY, 0), ¦ (GUEST_ACTIVITY, 3),
# After the SIPI the entry controls still say long mode, which real mode cannot have.
rv_exit ¦ exit-sipi-long-mode ¦ (ENTRY_CONTROLS, ENTRY_VALUE_32), ¦ (ENTRY_CONTROLS, 0xd3ff),
# After the SIPI an event is left to deliver: #GP with an error code.
rv_exit ¦ exit-sipi-event-left ¦ (ENTRY_EVENT, 0), ¦ (ENTRY_EVENT, 0x8000_0b0d),
# The SIPI's vector is the qualification's low 9 bits, not 8.
rv_exit ¦ exit-sipi-vector-9-bits ¦ start_fields(init_cr0(cr0, fixed0), cr4, qualification % 256) ¦ start_fields(init_cr0(cr0, fixed0), cr4, qualification % 512)
# CR4 after the SIPI is 0, without the bits that VMX operation needs.
rv_exit ¦ exit-sipi-cr4-zero ¦ start_fields(init_cr0(cr0, fixed0), cr4, qualification % 256) ¦ start_fields(init_cr0(cr0, fixed0), 0, qualification % 256)
# CR0 after the SIPI loses the cache bits, CD and NW, which INIT keeps.
rv_exit ¦ exit-sipi-cr0-cache-lost ¦ (old & 0x6000_0000) | 0x10 ¦ 0x10
# CR0 after the SIPI has PE and PG, as the fixed bits say without an unrestricted guest.
rv_exit ¦ exit-sipi-cr0-protected ¦ (fixed0 & 0x7fff_fffe) ¦ fixed0
# CR0 after the SIPI has no ET.
rv_exit ¦ exit-sipi-cr0-no-et ¦ (old & 0x6000_0000) | 0x10 | ¦ (old & 0x6000_0000) |
# EDX after the SIPI is 0, not the processor's signature.
rv_exit ¦ exit-sipi-edx-zero ¦ regs.rdx = id[0] as u64; ¦ regs.rdx = 0;
# EDX after the SIPI is CPUID leaf 1's EBX, not its EAX.
rv_exit ¦ exit-sipi-edx-ebx ¦ regs.rdx = id[0] as u64; ¦ regs.rdx = id[1] as u64;
# RBX keeps what it had before INIT.
rv_exit ¦ exit-sipi-rbx-kept ¦ regs.rbx = 0;⏎    regs.rbp = 0; ¦ regs.rbp = 0;
# A VMWRITE that the processor refuses at the SIPI is taken as done.
rv_exit ¦ exit-sipi-write-fail-ignored ¦ if !write_fields(hw, &fields) {⏎        return VMCS_FAILED;⏎    }⏎    regs.rax = 0; ¦ write_fields(hw, &fields);⏎    regs.rax = 0;

# ---- rv_exit: HLT

# No HLT parks the processor: the firmware's and Linux's parked processors halt, and a SIPI that
# comes while the host handles their INIT is lost.
rv_exit ¦ exit-hlt-never-parks ¦ if !bsp && !bit(rflags, 9) && nested(hw) { ¦ if false {
# The bootstrap processor parks too, where INIT would reset the machine.
rv_exit ¦ exit-hlt-parks-bsp ¦ if !bsp && !bit(rflags, 9) && nested(hw) { ¦ if !bit(rflags, 9) && nested(hw) {
# A processor parks though interrupts are on, which would have woken it.
rv_exit ¦ exit-hlt-parks-with-interrupts ¦ if !bsp && !bit(rflags, 9) && nested(hw) { ¦ if !bsp && nested(hw) {
# The trap flag (bit 8) is taken for the interrupt flag.
rv_exit ¦ exit-hlt-wrong-flag ¦ if !bsp && !bit(rflags, 9) && nested(hw) { ¦ if !bsp && !bit(rflags, 8) && nested(hw) {
# A processor parks also where the hypervisor runs on the processor itself, where nothing loses
# the SIPI, and where the wait-for-SIPI state's differences from HLT matter: the SMIs that the
# firmware sends every processor, and the firmware's second SIPI.
rv_exit ¦ exit-hlt-parks-unnested ¦ if !bsp && !bit(rflags, 9) && nested(hw) { ¦ if !bsp && !bit(rflags, 9) {
# The hypervisor bit is read from bit 30 of ECX.
rv_exit ¦ exit-nested-wrong-bit ¦ bit(id[2] as u64, 31) ¦ bit(id[2] as u64, 30)
# The hypervisor bit is read from EDX.
rv_exit ¦ exit-nested-wrong-register ¦ bit(id[2] as u64, 31) ¦ bit(id[3] as u64, 31)
# The hypervisor bit is read from the hypervisor's own leaf.
rv_exit ¦ exit-nested-wrong-leaf ¦ hw_cpuid(hw, 1, 0, &mut id);⏎    bit(id[2] as u64, 31) ¦ hw_cpuid(hw, 0x4000_0000, 0, &mut id);⏎    bit(id[2] as u64, 31)
# The hypervisor is taken to run under a hypervisor everywhere.
rv_exit ¦ exit-nested-always ¦ bit(id[2] as u64, 31) ¦ true
# A VMREAD of RFLAGS that fails is gone past, and the processor decides on 0.
rv_exit ¦ exit-hlt-read-fail-ignored ¦ if hw_vmread(hw, GUEST_RFLAGS, &mut rflags) != 0 {⏎        return VMCS_FAILED;⏎    }⏎    if !bsp ¦ let _ = hw_vmread(hw, GUEST_RFLAGS, &mut rflags);⏎    if !bsp
# The HLT is gone past but the processor does not halt: it runs on.
rv_exit ¦ exit-hlt-runs-on ¦ if hw_vmwrite(hw, GUEST_ACTIVITY, 1) != 0 {⏎        return VMCS_FAILED;⏎    }⏎    0⏎} ¦ 0⏎}
# The processor waits for a SIPI after every HLT, the bootstrap processor too.
rv_exit ¦ exit-hlt-always-waits ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 1) ¦ hw_vmwrite(hw, GUEST_ACTIVITY, 3)
# The processor halts on the HLT itself: once woken, it runs the HLT again.
rv_exit ¦ exit-hlt-not-skipped ¦ let status = skip_instruction(hw, config);⏎    if status != 0 {⏎        return status;⏎    }⏎    if hw_vmwrite(hw, GUEST_ACTIVITY, 1) ¦ if hw_vmwrite(hw, GUEST_ACTIVITY, 1)
# A HLT is handled as INVD: gone past, with no halt.
rv_exit ¦ exit-hlt-as-invd ¦ exit_hlt(hw, config, bsp) ¦ skip_instruction(hw, config)
# Outside the proofs (that a handled exit lets the guest go on), so it survives: HLT stops the
# machine, as an exit that ratvisor does not handle.
~rv_exit ¦ x-exit-hlt-unhandled ¦ } else if reason == EXIT_HLT {⏎        exit_hlt(hw, config, bsp)⏎    } ¦ }

# ---- ratvisor: the run loop

# A no-op control, so it survives: a doc comment of ratvisor changes, which shows that its trial
# can pass.
~ratvisor ¦ x-baseline-main ¦ /// Says why the hypervisor does not start on this processor ¦ /// Says why the hypervisor will not start on this processor
# An exit for CPUID is taken as handled, but nothing was done: the guest stays at the instruction.
ratvisor ¦ main-cpuid-not-done ¦     handle_exit(hw, regs, config, reason, bsp)⏎} ¦     if reason == 10 {⏎        return 0;⏎    }⏎    handle_exit(hw, regs, config, reason, bsp)⏎}
# The guest goes on after its CPUID, but without the answer.
ratvisor ¦ main-cpuid-no-answer ¦     handle_exit(hw, regs, config, reason, bsp)⏎} ¦     if reason == 10 {⏎        return go_past(hw, config);⏎    }⏎    handle_exit(hw, regs, config, reason, bsp)⏎}
# The first entry is a VMRESUME.
ratvisor ¦ main-first-entry-resume ¦ let mut launched: u64 = 0; ¦ let mut launched: u64 = 1;
# Every entry is a VMLAUNCH, also once the guest has run.
ratvisor ¦ main-launch-again ¦ launched = 1; ¦ launched = 0;
# Bit 30 of the exit reason in place of bit 31: a failed entry is handled as an exit.
ratvisor ¦ main-entry-failure-bit ¦ if bit(reason, 31) { ¦ if bit(reason, 30) {
# After a failed entry the loop goes on, and handles it as an exit.
ratvisor ¦ main-entry-failure-goes-on ¦ return ENTRY_FAILED; ¦
# A failed entry returns the code of a refused VMLAUNCH (below 0x100), which says that no guest
# has run.
ratvisor ¦ x-main-entry-failure-low ¦ return ENTRY_FAILED; ¦ return LAUNCH_REFUSED;
# A refused VMRESUME returns the code of a refused VMLAUNCH (below 0x100), which says that no
# guest has run.
ratvisor ¦ main-resume-refused-low ¦ return if launched == 0 { LAUNCH_REFUSED } else { RESUME_REFUSED }; ¦ return LAUNCH_REFUSED;
# A refused VMLAUNCH returns the code of a refused VMRESUME, which halts the machine where the
# firmware could have gone on without the hypervisor.
ratvisor ¦ x-main-launch-refused-stops ¦ return if launched == 0 { LAUNCH_REFUSED } else { RESUME_REFUSED }; ¦ return RESUME_REFUSED;
# An entry refused without an error number (1) is handled as an exit.
ratvisor ¦ main-entry-refused-1 ¦ if enter(hw, regs, launched, config, layout, launch, bsp) != 0 { ¦ if enter(hw, regs, launched, config, layout, launch, bsp) > 1 {
# A VMREAD of the exit reason refused without an error number (1) is taken as done.
ratvisor ¦ x-main-reason-read-fail-1 ¦ if hw_vmread(hw, EXIT_REASON, &mut reason) != 0 { ¦ if hw_vmread(hw, EXIT_REASON, &mut reason) > 1 {
# handle_exit gets the whole exit reason, not its basic reason (bits 0 to 15).
ratvisor ¦ main-reason-unmasked ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed); ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason, bsp, &mut typed, &mut owed);
# handle_exit gets 17 bits of the exit reason, not 16.
ratvisor ¦ main-reason-17-bits ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed); ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x2_0000, bsp, &mut typed, &mut owed);
# handle_exit gets the exit reason modulo 0x10001, not its low 16 bits.
ratvisor ¦ main-reason-mask-off-by-one ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed); ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0001, bsp, &mut typed, &mut owed);
# handle_exit gets the high half of the exit reason, which is 0 for every exit but a few, so that
# the guest's first exit stops the machine.
ratvisor ¦ x-main-reason-high-half ¦ handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed) ¦ handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason / 0x1_0000, bsp, &mut typed, &mut owed)
# A stop of handle_exit below 0x103 is ignored, and the guest is entered again.
ratvisor ¦ x-main-stop-ignored ¦ &mut owed);⏎        if stop != 0 { ¦ &mut owed);⏎        let stop = if stop > 0x102 { stop } else { 0 };⏎        if stop != 0 {
# handle_exit's answer is taken modulo 0x102: an exit that ratvisor does not handle lets the guest
# go on, and later stops come back as refusals below 0x100.
ratvisor ¦ x-main-stop-masked ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed); ¦ let stop = handle(hw, regs, config, layout, shell, disks, &mut fours, &mut sixes, &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed) % 0x102;
# A stop of handle_exit comes back below 0x100, as if no guest had run.
ratvisor ¦ x-main-stop-returned-low ¦             return stop;⏎        }⏎    }⏎ ¦             return stop % 0x100;⏎        }⏎    }⏎
# After a stop of handle_exit, the guest is entered again.
ratvisor ¦ x-main-stop-continued ¦             return stop;⏎        }⏎    }⏎ ¦             continue;⏎        }⏎    }⏎
# A VMCALL for the shell that cannot be gone past goes on.
ratvisor ¦ main-shell-stop-ignored ¦ let stop = go_past(hw, config);⏎        if stop != 0 { ¦ let stop = go_past(hw, config);⏎        if stop == 0x107 {
# The shell's answer goes to the guest's XCR0.
ratvisor ¦ main-shell-answer-xcr0 ¦ let answer = take_key(hw, layout, shell, disks, fours, sixes, *typed, bit(regs.r8, 0)); ¦ let answer = take_key(hw, layout, shell, disks, fours, sixes, *typed, bit(regs.r8, 0));⏎        regs.xcr0 = answer;
# The shell still takes keys after `boot`, from the operating system.
ratvisor ¦ main-shell-never-closed ¦ bsp && shell.open ¦ bsp

# ---- ratvisor: rv_main

# The layout is never checked.
ratvisor ¦ main-layout-unchecked ¦ if !layout_fits(layout) {⏎        return refuse(hw, BAD_LAYOUT, bsp);⏎    } ¦
# A layout that does not fit is reported with ENTRY_FAILED (0x100), which halts the machine
# before VMX is ever touched, where the firmware could have gone on.
ratvisor ¦ x-main-layout-refusal-stops ¦ return refuse(hw, BAD_LAYOUT, bsp); ¦ return refuse(hw, ENTRY_FAILED, bsp);
# probe's answer is not looked at.
ratvisor ¦ main-probe-unchecked ¦ let status = probe(hw, launch, &mut config);⏎    if status != 0 {⏎        return refuse(hw, status, bsp);⏎    } ¦ probe(hw, launch, &mut config);
# The guest's XCR0 is never checked.
ratvisor ¦ main-xcr0-unchecked ¦ if !xcr0_fits(regs.xcr0, config.xcr0_may) {⏎        return refuse(hw, BAD_FIRMWARE, bsp);⏎    } ¦
# enter_vmx's answer is not looked at.
ratvisor ¦ main-enter-unchecked ¦ let status = enter_vmx(hw, &config, layout);⏎    if status != 0 {⏎        return refuse(hw, status, bsp);⏎    } ¦ enter_vmx(hw, &config, layout);
# The EPT and the MSR bitmap are never stored.
ratvisor ¦ main-tables-not-stored ¦ store_tables(hw, layout, &config); ¦
# The guest is entered exactly when the VMCS could not be filled in.
ratvisor ¦ main-fill-inverted ¦ if !fill_vmcs(hw, &config, layout, launch) { ¦ if fill_vmcs(hw, &config, layout, launch) {
# After a refused VMWRITE, VMX is left on, and the firmware gets a code that says that it is off.
ratvisor ¦ main-fill-failure-left-on ¦ let status = leave_vmx(hw, layout, VMWRITE_FAILED); ¦ let status = VMWRITE_FAILED;
# After a refused VMWRITE, VMXOFF comes with the VMCS still current, without VMCLEAR.
ratvisor ¦ main-vmxoff-with-current-vmcs ¦ let status = leave_vmx(hw, layout, VMWRITE_FAILED); ¦ let status = if rv_hw::hw_vmxoff(hw) == 0 { VMWRITE_FAILED } else { VMCS_FAILED };
# ENTRY_FAILED (0x100) is taken for a refusal, and handed to leave_vmx.
ratvisor ¦ main-leave-boundary ¦     if stop < 0x100 {⏎        if answer ¦     if stop <= 0x100 {⏎        if answer
# After a refused VMLAUNCH, VMXOFF comes with the VMCS still current, without VMCLEAR.
ratvisor ¦ main-vmxoff-after-refused-entry ¦ let status = leave_vmx(hw, layout, stop); ¦ let status = if rv_hw::hw_vmxoff(hw) == 0 { stop } else { 0x105 };
# leave_vmx's answer is not looked at: the refusal goes back to the firmware, below 0x100, though
# VMX may still be on.
ratvisor ¦ x-main-leave-result-ignored ¦         let status = leave_vmx(hw, layout, stop);⏎        return report(hw, status, bsp); ¦         leave_vmx(hw, layout, stop);⏎        return report(hw, stop, bsp);
# A stop after the guest has run is reported with a code below 0x100, as if none had run.
ratvisor ¦ main-stop-reported-low ¦ return report(hw, status, bsp);⏎    }⏎    stop ¦ return report(hw, status, bsp);⏎    }⏎    stop % 0x100

# ---- ratvisor: the processors' agreement, and which is the bootstrap processor

# A processor that does not start does not tell the others, which may then start without it.
ratvisor ¦ main-refuse-silent ¦ let _ = hw_agree(hw, 0);⏎ ¦
# The guest is entered whatever the others answered.
ratvisor ¦ main-none-start-enters ¦ if answer == NONE_START { ¦ if false {
# The others are never asked: the guest is entered at once.
ratvisor ¦ main-agree-skipped ¦ let answer = hw_agree(hw, 1); ¦ let answer = TOGETHER;
# Outside the proofs (the hardware's success), so it survives: the processor says that it is not
# ready when it is, and so no processor starts. No contract can demand that the guest is entered.
~ratvisor ¦ x-main-agree-not-ready ¦ let answer = hw_agree(hw, 1); ¦ let answer = hw_agree(hw, 0);
# After the processors agreed to start together, one whose VMLAUNCH the processor refused goes
# back to the firmware, outside VMX, while the others' guests run.
ratvisor ¦ main-together-backs-out ¦ if answer == TOGETHER { ¦ if false {
# The same, by taking the answer for "alone" (ALONE, 2), which this crate does not import.
ratvisor ¦ main-together-taken-for-alone ¦ if answer == TOGETHER { ¦ if answer == 2 {
# The same, by returning a refusal code, below 0x100, with VMX still on.
ratvisor ¦ main-together-refusal-low ¦ stop);⏎            return LAUNCH_REFUSED_LATE; ¦ stop);⏎            return LAUNCH_REFUSED;
# The run loop takes bit 9 of IA32_APIC_BASE, which is reserved, for the bootstrap processor's
# flag: every processor takes itself for another, and INIT to the bootstrap processor makes it
# wait for a SIPI.
ratvisor ¦ main-bsp-wrong-bit ¦ // Read again for the run loop, which holds INIT to it: the probe may have written MSRs.⏎    let bsp = bit(hw_rdmsr(hw, IA32_APIC_BASE), 8); ¦ // Read again for the run loop, which holds INIT to it: the probe may have written MSRs.⏎    let bsp = bit(hw_rdmsr(hw, IA32_APIC_BASE), 9);
# The run loop takes the flag as read before the probe, which may have written MSRs since.
ratvisor ¦ main-bsp-stale ¦ // Read again for the run loop, which holds INIT to it: the probe may have written MSRs.⏎    let bsp = bit(hw_rdmsr(hw, IA32_APIC_BASE), 8);⏎ ¦
# Outside the proofs (the hardware's success), so it survives: a processor other than the
# bootstrap processor starts though it cannot wait for a SIPI; at its first INIT, or its first HLT
# with interrupts off, the processor would refuse the entry, and the machine would stop. No
# contract can demand that an entry works.
~ratvisor ¦ x-main-no-sipi-check ¦ if !bsp && !bit(misc, 8) { ¦ if false {
# Outside the proofs (the hardware's success), so it survives: a processor without the HLT
# activity state starts; at the guest's first HLT the processor would refuse the entry, and the
# machine would stop. No contract can demand that an entry works.
~ratvisor ¦ x-main-no-halt-check ¦ if !bit(misc, 6) {⏎        return refuse(hw, NO_HALT_STATE, bsp);⏎    } ¦

# ---- A virtual machine's tables, its VMCS and its entry

# A machine's memory may leave the pool at its start.
rv_tables ¦ vm-below-pool ¦ && layout.pool << 30 <= base ¦
# Or at its end.
rv_tables ¦ vm-past-pool ¦ && base + size <= layout.pool_end << 30 ¦
# A machine's memory may start inside a page of 2 MiB.
rv_tables ¦ vm-not-aligned ¦ {⏎    base % 0x20_0000 == 0⏎        && size ¦ {⏎    size
# The machine is given the page past its end.
rv_tables ¦ vm-page-past-end ¦ if at < size {⏎            table[i as usize] ¦ if at <= size {⏎            table[i as usize]
# The machine's addresses are not moved to its base: it has the first gigabytes, the hypervisor's.
rv_tables ¦ vm-not-moved ¦ table[i as usize] = base + at + 0xb7; ¦ table[i as usize] = at + 0xb7;
# A machine of more than 3 GiB is given the gigabyte past its end.
rv_tables ¦ vm-gigabyte-past-end ¦ if at < size {⏎                table[i] ¦ if at <= size {⏎                table[i]
# Or the first gigabytes of the memory, the hypervisor's among them.
rv_tables ¦ vm-gigabyte-not-moved ¦ table[i] = base + at + 0xb7; ¦ table[i] = at + 0xb7;
# Its memory may start inside a gigabyte.
rv_tables ¦ vm-large-not-aligned ¦ base % 0x4000_0000 == 0 && size ¦ size
# The machine reads the processor's own local APIC, not the one that ratvisor keeps for it.
rv_tables ¦ vm-apic-open ¦     page[32] = 0xffff_ffff_ffff_ffff; // reads of the local APIC, 0x800 to 0x83f⏎ ¦
# The machine writes IA32_MISC_ENABLE itself, so it can take no-execute from the host.
rv_tables ¦ vm-bitmap-misc-open ¦ page[261] = 0xff8f_ffff_ffff_ffff; ¦ page[261] = 0xff8f_ffff_ffff_ffff;⏎    page[262] = 0;
# The machine keeps the bitmap of the firmware's guest, which leaves most MSRs open.
rv_tables ¦ vm-bitmap-kept ¦ let bitmap = vm_bitmap();⏎    hw_store_page(hw, PAGE_MSR_BITMAP, &bitmap);⏎ ¦
# Memory of 3 GiB is refused, though a machine can have it.
rv_tables ¦ fits-not-three ¦ && (size <= 0xc000_0000 || base ¦ && (size < 0xc000_0000 || base
# A machine at the very end of the pool is refused.
rv_tables ¦ fits-not-last ¦ && base + size <= layout.pool_end << 30 ¦ && base + size < layout.pool_end << 30
# A machine at the very start of the pool is refused.
rv_tables ¦ fits-not-first ¦ && layout.pool << 30 <= base ¦ && layout.pool << 30 < base
# The machine's I/O instructions reach the devices.
rv_setup ¦ vm-io-open ¦ const VM_PRIMARY_VALUE: u64 = 0x9500_61fa; ¦ const VM_PRIMARY_VALUE: u64 = 0x9400_61fa;
# The machine starts elsewhere than Linux.
rv_setup ¦ vm-starts-elsewhere ¦ (GUEST_RIP, 0x100000), ¦ (GUEST_RIP, 0x100200),
# The tables of the guest before stay in place for the machine.
rv_setup ¦ vm-tables-not-stored ¦     store_vm_tables(hw, layout, base, size);⏎ ¦
# The VMCS is not cleared before the machine's tables change.
rv_setup ¦ vm-no-vmclear ¦ if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return false;⏎    }⏎    store_vm_tables ¦ store_vm_tables
# The processor's CR4 is not looked at again, though the host's state in the VMCS restates it.
rv_setup ¦ vm-cr4-not-read-again ¦         && hw_read_cr4(hw) == config.host_cr4⏎ ¦
# The firmware's guest comes back with a machine's EPT and bitmap.
rv_setup ¦ back-tables-not-stored ¦     store_tables(hw, layout, config);⏎ ¦
# The VMCS is not cleared before the firmware's guest comes back.
rv_setup ¦ back-no-vmclear ¦ {⏎    if hw_vmclear(hw, page_address(layout, PAGE_VMCS)) != 0 {⏎        return false;⏎    }⏎    if vmx_there ¦ {⏎    if vmx_there
# The host's CR4 is not looked at again for it.
rv_setup ¦ back-cr4-not-read ¦ || hw_read_cr4(hw) != config.host_cr4 {⏎        return false; ¦ {⏎        return false;
# The fields of the guest before stay in the VMCS.
rv_setup ¦ vm-fields-not-filled ¦ still_fits(hw, config) && fill_vm(hw, config, layout, start) ¦ still_fits(hw, config)

# ---- rv_volumes

# A no-op control, so it survives: a doc comment of rv_volumes changes, which shows that its trial
# can pass.
~rv_volumes ¦ x-baseline-volumes ¦ /// Room for what is copied at once: 64 sectors. ¦ /// Room for 64 sectors, which is what is copied at once.
# What a change of the volumes leads to is not kept before the change is.
rv_volumes ¦ vol-commit-before-data ¦     if !disk.flush() {⏎        return false;⏎    }⏎    if !disk.write(&Order { at, words }) {⏎        return false;⏎    }⏎ ¦     if !disk.write(&Order { at, words }) {⏎        return false;⏎    }⏎    if !disk.flush() {⏎        return false;⏎    }⏎
# A change of the volumes is said to be made while a crash can still lose it.
rv_volumes ¦ vol-commit-not-kept ¦     disk.flush()⏎}⏎ ¦     true⏎}⏎
# A cleared map or chunk keeps its last 64 sectors.
rv_volumes ¦ vol-clear-short ¦     while done < sectors {⏎        if !disk.write( ¦     while done + 64 < sectors {⏎        if !disk.write(
# A cleared chunk holds ones.
rv_volumes ¦ vol-clear-ones ¦         buffer[i as usize] = 0; ¦         buffer[i as usize] = 1;
# Each part of a copy is the first part again.
rv_volumes ¦ vol-copy-first-part ¦ disk.read(from + done, &mut *buffer) ¦ disk.read(from, &mut *buffer)
# An entry one past the last chunk is taken for a chunk.
rv_volumes ¦ vol-entry-past-chunks ¦             if to > refs.len() as u64 { ¦             if to > refs.len() as u64 + 1 {
# Each place that leads to a chunk is counted twice.
rv_volumes ¦ vol-counted-twice ¦                 refs[(to - 1) as usize] += 1; ¦                 refs[(to - 1) as usize] += 2;
# A deleted volume's places at the first chunk still count.
rv_volumes ¦ vol-first-chunk-kept ¦                 refs[(to - 1) as usize] -= 1; ¦                 refs[(to - 1) as usize] -= if to == 1 { 0 } else { 1 };
# A chunk that one volume uses is taken for a free one.
rv_volumes ¦ vol-used-is-free ¦         if refs[i as usize] == 0 {⏎            return i; ¦         if refs[i as usize] == 1 {⏎            return i;
# A new area keeps the records of the volumes that were there.
rv_volumes ¦ vol-format-old-records ¦ if !clear(disk, TABLE, VOLUMES, buffer) || ¦ if !clear(disk, TABLE, 0, buffer) ||
# A new area says that it has more chunks than there is room for.
rv_volumes ¦ vol-format-too-small ¦ DATA + chunks * CHUNK_SECTORS {⏎        return Outcome::Refused;⏎    }⏎    forget(refs);⏎    let words = area_words(chunks, name); ¦ DATA + chunks * (CHUNK_SECTORS / 2) {⏎        return Outcome::Refused;⏎    }⏎    forget(refs);⏎    let words = area_words(chunks, name);
# What says how many chunks an area has is not checked.
rv_volumes ¦ vol-chunks-unchecked ¦  || words[1] > CHUNKS { ¦  {
# An area without volumes is loaded as one with.
rv_volumes ¦ vol-load-any-area ¦     if words[0] != AREA && words[0] != AREA_NEXT || words[1] != chunks { ¦     if words[1] != chunks {
# An area is loaded with fewer counts than it has chunks.
rv_volumes ¦ vol-load-other-count ¦     if words[0] != AREA && words[0] != AREA_NEXT || words[1] != chunks { ¦     if words[0] != AREA && words[0] != AREA_NEXT {
# An area that the drive did not flush is said to be loaded.
rv_volumes ¦ vol-load-not-flushed ¦     if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    let mut words = [0u64; 64]; ¦     if !disk.flush() {⏎        return Outcome::Done;⏎    }⏎    let mut words = [0u64; 64];
# A record with a size over the most ends the checks, and the volumes are said to be good.
rv_volumes ¦ vol-load-any-size ¦             if words[1] > VOLUME_SECTORS {⏎                return Outcome::Refused; ¦             if words[1] > VOLUME_SECTORS {⏎                return Outcome::Done;
# A map that leads out of the area ends the checks, and the volumes are said to be good.
rv_volumes ¦ vol-load-bad-map ¦                 Tally::Bad => return Outcome::Refused, ¦                 Tally::Bad => return Outcome::Done,
# The last volume is neither checked nor counted.
rv_volumes ¦ vol-load-not-last ¦     while vol < VOLUMES {⏎        if !disk.read(TABLE + vol, &mut words) { ¦     while vol < VOLUMES - 1 {⏎        if !disk.read(TABLE + vol, &mut words) {
# A new volume takes the place of one that is there.
rv_volumes ¦ vol-create-over ¦     if words[0] == VOLUME {⏎        return Creation::NumberTaken;⏎    }⏎    let record ¦     let record
# A new volume has the map that a deleted one left, and so its chunks.
rv_volumes ¦ vol-create-old-map ¦ if !clear(disk, MAPS + vol * MAP_SECTORS, MAP_SECTORS, buffer) || ¦ if !clear(disk, MAPS + vol * MAP_SECTORS, 0, buffer) ||
# A new volume can be larger than its map.
rv_volumes ¦ vol-create-too-large ¦     if sectors > VOLUME_SECTORS {⏎        return Creation::BadSize;⏎    } ¦     if false {⏎        return Creation::BadSize;⏎    }
# A new volume can be created at an out-of-range volume number.
rv_volumes ¦ vol-create-vol-out-of-range ¦     if vol >= VOLUMES {⏎        return Creation::NumberTaken;⏎    } ¦     if false {⏎        return Creation::NumberTaken;⏎    }
# A clone takes the place of a volume that is there.
rv_volumes ¦ vol-clone-over ¦     if to_words[0] == VOLUME {⏎        return Creation::NumberTaken;⏎    }⏎    if !copy( ¦     if to_words[0] == VOLUME && to == 127 {⏎        return Creation::NumberTaken;⏎    }⏎    if !copy(
# A clone of volume 0 is made also where there is no such volume.
rv_volumes ¦ vol-clone-nothing ¦     if from_words[0] != VOLUME {⏎        return Creation::NoSource;⏎    }⏎    if to >= VOLUMES { ¦     if from == 0 {⏎        from_words[0] = VOLUME;⏎    }⏎    if from_words[0] != VOLUME {⏎        return Creation::NoSource;⏎    }⏎    if to >= VOLUMES {
# Every clone has the first volume's map.
rv_volumes ¦ vol-clone-first ¦     }⏎    if !copy(disk, MAPS + from * MAP_SECTORS, MAPS + to * MAP_SECTORS, MAP_SECTORS, buffer) {⏎        return Creation::DriveFailed; ¦     }⏎    if !copy(disk, MAPS, MAPS + to * MAP_SECTORS, MAP_SECTORS, buffer) {⏎        return Creation::DriveFailed;
# A clone has the first half of the map only.
rv_volumes ¦ vol-clone-half ¦ MAPS + to * MAP_SECTORS, MAP_SECTORS, buffer) {⏎        return Creation::DriveFailed; ¦ MAPS + to * MAP_SECTORS, MAP_SECTORS / 2, buffer) {⏎        return Creation::DriveFailed;
# The chunks that a clone shares still count as its original's own, which then writes them in place.
rv_volumes ¦ vol-clone-not-counted ¦     match count_in(disk, refs, to, buffer) {⏎        Tally::Counted => Creation::Created, ¦     if refs.len() > 0 {⏎        return Creation::Created;⏎    }⏎    match count_in(disk, refs, to, buffer) {⏎        Tally::Counted => Creation::Created,
# The chunks of a deleted volume are never free.
rv_volumes ¦ vol-delete-not-counted ¦ &nothing) || !count_out(disk, refs, vol, buffer) { ¦ &nothing) {
# The first volume is deleted instead.
rv_volumes ¦ vol-delete-first ¦     if !commit(disk, TABLE + vol, &nothing) ¦     if !commit(disk, TABLE, &nothing)
# A hole in a volume reads as ones.
rv_volumes ¦ vol-read-hole-ones ¦                 to[i] = 0; ¦                 to[i] = 1;
# Every read of a chunk is of its first sectors.
rv_volumes ¦ vol-read-chunk-start ¦             if disk.read(DATA + chunk * CHUNK_SECTORS + sector % CHUNK_SECTORS, to) { ¦             if disk.read(DATA + chunk * CHUNK_SECTORS, to) {
# One volume more than there are records for.
rv_volumes ¦ vol-place-one-more ¦     if vol >= VOLUMES || words == 0 ¦     if vol > VOLUMES || words == 0
# A request goes past the volume's end.
rv_volumes ¦ vol-place-past-end ¦  || count > sectors - sector || ¦  ||
# A request goes on into the area's next chunk, which may be another volume's.
rv_volumes ¦ vol-place-two-chunks ¦  || count > CHUNK_SECTORS - sector % CHUNK_SECTORS { ¦  {
# A request to a volume that is not there.
rv_volumes ¦ vol-place-nowhere ¦     if record[0] != VOLUME || sector >= sectors ¦     if sector >= sectors
# Every volume has the first one's map.
rv_volumes ¦ vol-place-first-map ¦     if !disk.read(MAPS + vol * MAP_SECTORS + chunk / 64, &mut record) { ¦     if !disk.read(MAPS + chunk / 64, &mut record) {
# There is always a free chunk, even one past the last.
rv_volumes ¦ vol-own-past-last ¦     if free == refs.len() as u64 { ¦     if free > refs.len() as u64 {
# What the shared chunk holds is not copied: the rest of it reads as zeros after a write.
rv_volumes ¦ vol-own-not-copied ¦     let filled = if was == 0 { ¦     let filled = if was < CHUNKS {
# The map leads to the new chunk though the copy failed.
rv_volumes ¦ vol-own-copy-failed ¦     if !filled {⏎        return Own::Broken; ¦     let filled = filled || true;⏎    if !filled {⏎        return Own::Broken;
# The map leads to the chunk before the new one.
rv_volumes ¦ vol-own-chunk-before ¦ words[(chunk % 64) as usize] = free + 1; ¦ words[(chunk % 64) as usize] = free;
# The map of the first volume gets the new chunk.
rv_volumes ¦ vol-own-first-map ¦     if !commit(disk, MAPS + vol * MAP_SECTORS + chunk / 64, &words) { ¦     if !commit(disk, MAPS + chunk / 64, &words) {
# The chunk that the volume no longer uses still counts it.
rv_volumes ¦ vol-own-old-counted ¦         refs[(was - 1) as usize] -= 1; ¦         refs[(was - 1) as usize] -= 0;
# The new chunk still counts as free, so that the next volume to write gets it too.
rv_volumes ¦ vol-own-still-free ¦     refs[free as usize] = 1; ¦     refs[free as usize] = 0;
# Every write to a chunk is to its first sectors.
rv_volumes ¦ vol-overwrite-start ¦ at: DATA + chunk * CHUNK_SECTORS + sector % CHUNK_SECTORS, words: from ¦ at: DATA + chunk * CHUNK_SECTORS, words: from
# A chunk that a clone shares is written in place, so that the clone changes too.
rv_volumes ¦ vol-write-shared ¦         if refs[chunk as usize] == 1 { ¦         if refs[chunk as usize] >= 1 {
# A write that failed is said to be done, and one that was done to have failed.
rv_volumes ¦ vol-write-failed-done ¦             if overwrite(disk, refs, vol, sector, from, chunk) { Outcome::Done } else { Outcome::Failed }⏎ ¦             if overwrite(disk, refs, vol, sector, from, chunk) { Outcome::Failed } else { Outcome::Done }⏎
# Where there is no free chunk, the write says that the drive failed.
rv_volumes ¦ vol-full-fails ¦         Own::NoRoom => Outcome::Full, ¦         Own::NoRoom => Outcome::Failed,
# A clone of a volume to itself is said to be done, though nothing was cloned.
rv_volumes ¦ vol-clone-itself-done ¦     if from >= VOLUMES {⏎        return Creation::NoSource;⏎    } ¦     if from == to {⏎        return Creation::Created;⏎    }⏎    if from >= VOLUMES {⏎        return Creation::NoSource;⏎    }
# A write that is not valid is said to have found no free chunk, where the area has no chunks.
rv_volumes ¦ vol-write-invalid-full ¦         Place::Wrong => return Outcome::Refused,⏎        Place::Unread => return Outcome::Failed, ¦         Place::Wrong => return if refs.len() == 0 { Outcome::Full } else { Outcome::Refused },⏎        Place::Unread => return Outcome::Failed,
# An area of one chunk is not loaded, and said to be full.
rv_volumes ¦ vol-load-one-chunk-full ¦     if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    let mut words = [0u64; 64];⏎    if !disk.read(0, &mut words) { ¦     if chunks == 1 {⏎        return Outcome::Full;⏎    }⏎    if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    let mut words = [0u64; 64];⏎    if !disk.read(0, &mut words) {
# An area with a volume of the largest size is not loaded.
rv_volumes ¦ vol-load-refuses-largest ¦             if words[1] > VOLUME_SECTORS { ¦             if words[1] >= VOLUME_SECTORS {
# The last chunk that is free is never given out.
rv_volumes ¦ vol-own-keeps-last ¦     if free == refs.len() as u64 { ¦     if free + 1 >= refs.len() as u64 {
# A hole in a volume cannot be read, and the drive is blamed.
rv_volumes ¦ vol-read-hole-fails ¦         Place::Unread => Outcome::Failed,⏎        Place::Nothing => { ¦         Place::Unread => Outcome::Failed,⏎        Place::Nothing => {⏎            if to.len() > 0 {⏎                return Outcome::Failed;⏎            }
# A volume that is not there is said to be deleted.
rv_volumes ¦ vol-delete-nothing-done ¦     if words[0] != VOLUME {⏎        return Outcome::Refused;⏎    }⏎    let nothing ¦     if words[0] != VOLUME {⏎        return Outcome::Done;⏎    }⏎    let nothing
# What was written is said to be kept though the drive did not keep it.
rv_volumes ¦ vol-keep-failed-done ¦     if disk.flush() { Outcome::Done } else { Outcome::Failed } ¦     if disk.flush() { Outcome::Done } else { Outcome::Done }
# `create` writes the record of a one-sector volume before its map is cleared, and then never returns: no
# answer is wrong, as there is none, but a crash finds a volume with an old map.
rv_volumes ¦ vol-create-record-stuck ¦     let record = volume_words(sectors, lo, hi);⏎ ¦     let record = volume_words(sectors, lo, hi);⏎    if sectors == 1 {⏎        let _written = disk.write(&Order { at: TABLE + vol, words: &record });⏎        loop {}⏎    }⏎
# `delete` of the last volume wipes the first sector of the area, and then never returns.
rv_volumes ¦ vol-delete-area-stuck ¦     let nothing = [0u64; 64];⏎    if !commit(disk, TABLE + vol, &nothing) || !count_out(disk, refs, vol, buffer) { ¦     let nothing = [0u64; 64];⏎    if vol == VOLUMES - 1 {⏎        let _written = disk.write(&Order { at: 0, words: &nothing });⏎        loop {}⏎    }⏎    if !commit(disk, TABLE + vol, &nothing) || !count_out(disk, refs, vol, buffer) {
# A write to a chunk that two maps lead to goes there in place, and then never returns: a crash finds the
# other volume changed.
rv_volumes ¦ vol-write-shared-stuck ¦         if refs[chunk as usize] == 1 {⏎ ¦         if refs[chunk as usize] == 2 {⏎            let _written = disk.write(&Order { at: DATA + chunk * CHUNK_SECTORS + sector % CHUNK_SECTORS, words: from });⏎            loop {}⏎        }⏎        if refs[chunk as usize] == 1 {⏎
# `load` marks an area that is not one of volumes as one, and then never returns.
rv_volumes ¦ vol-load-writes-stuck ¦     if words[0] != AREA && words[0] != AREA_NEXT || words[1] != chunks { ¦     if words[0] != AREA {⏎        words[0] = AREA;⏎        let _written = disk.write(&Order { at: 0, words: &words });⏎        loop {}⏎    }⏎    if words[0] != AREA && words[0] != AREA_NEXT || words[1] != chunks {
# `clone` writes the clone's record before its map: a crash between the two finds a clone that is not
# what the volume is.
rv_volumes ¦ vol-clone-record-first ¦     if !copy(disk, MAPS + from * MAP_SECTORS, MAPS + to * MAP_SECTORS, MAP_SECTORS, buffer) {⏎        return Creation::DriveFailed;⏎    }⏎    let record = volume_words(from_words[1], lo, hi);⏎    if !commit(disk, TABLE + to, &record) {⏎ ¦     let record = volume_words(from_words[1], lo, hi);⏎    if !commit(disk, TABLE + to, &record) {⏎        return Creation::DriveFailed;⏎    }⏎    if !copy(disk, MAPS + from * MAP_SECTORS, MAPS + to * MAP_SECTORS, MAP_SECTORS, buffer) {⏎
# `format` clears twice as many sectors as there are records, so a crash finds more changed than it says.
rv_volumes ¦ vol-format-clears-more ¦ if !clear(disk, TABLE, VOLUMES, buffer) || ¦ if !clear(disk, TABLE, VOLUMES * 2, buffer) ||
# A volume's record writes zero instead of the first half of its name.
rv_volumes ¦ vol-wrong-name-written ¦     words[2] = lo;⏎    words[3] = hi; ¦     words[2] = 0;⏎    words[3] = hi;
# `clone` commits the source volume's record, copying its name instead of the clone's own name.
rv_volumes ¦ vol-clone-copies-source-name ¦     if !commit(disk, TABLE + to, &record) { ¦     if !commit(disk, TABLE + to, &from_words) {
# A non-empty name that another volume already carries is accepted.
rv_volumes ¦ vol-duplicate-name-accepted ¦         Outcome::Done => Creation::NameTaken,⏎        Outcome::Refused => Creation::Created, ¦         Outcome::Done => Creation::Created,⏎        Outcome::Refused => Creation::Created,
# A malformed volume name is accepted instead of refused.
rv_volumes ¦ vol-malformed-name-accepted ¦     if !is_valid_name(lo, hi) {⏎        return Creation::BadName;⏎    }⏎    let mut taken: u64 = 0; ¦     if !is_valid_name(lo, hi) {⏎        return Creation::Created;⏎    }⏎    let mut taken: u64 = 0;

# ---- rv_nvme

# A no-op control, so it survives: a doc comment of rv_nvme changes, which shows that its trial can
# pass.
~rv_nvme ¦ x-baseline-nvme ¦ /// Stops the drives, for the firmware to have them back. ¦ /// Stops the drives, so that the firmware has them back.
# A command names the sector without the partition's start: another machine's, or the system's.
rv_nvme ¦ nvme-no-start ¦ from, second, start + sector, count - 1, 0] ¦ from, second, sector, count - 1, 0]
# A command names one sector more than it has.
rv_nvme ¦ nvme-one-more ¦ start + sector, count - 1, 0] ¦ start + sector, count, 0]
# A request may run past the partition's end.
rv_nvme ¦ nvme-past-end ¦         || count > sectors - sector⏎ ¦
# A request may start past it.
rv_nvme ¦ nvme-starts-past ¦ || sector >= sectors⏎ ¦ ⏎
# The memory is a page further than the buffer's.
rv_nvme ¦ nvme-memory-moved ¦ words: [what, 0, 0, from, second, ¦ words: [what, 0, 0, from.wrapping_add(4096), second,
# A request longer than its slot's buffer is taken.
rv_nvme ¦ nvme-longer-than-slot ¦ if all > SLOT_BYTES || done >= all ¦ if done >= all
# A slot's buffer runs into the next one's, and the last past the end.
rv_nvme ¦ nvme-slot-moved ¦     BUFFERS + slot % DISK_SLOTS * SLOT_BYTES ¦     BUFFERS + slot % DISK_SLOTS * SLOT_BYTES + 4096
# A command that failed is taken for a good one.
rv_nvme ¦ nvme-error-ignored ¦     slot + if done >> 49 == 0 { 0 } else { DISK_SLOTS } ¦     slot
# The command reads or writes at the partition's start, whatever sector was asked for.
rv_nvme ¦ nvme-always-first-sector ¦ second, start + sector, count - 1, 0] ¦ second, start, count - 1, 0]
# The command is for one sector, however many were asked for.
rv_nvme ¦ nvme-one-sector-only ¦ second, start + sector, count - 1, 0] ¦ second, start + sector, 0, 0]
# A read is given as a write.
rv_nvme ¦ nvme-other-command ¦     let what = kind + slot * 0x1_0000 ¦     let what = 1 + slot * 0x1_0000
# To flush the drive, the command has the first sector where nothing may be.
rv_nvme ¦ nvme-flush-names-sectors ¦ words: [what, 0, 0, 0, 0, 0, 0, 0] ¦ words: [what, 0, 0, 0, 0, start, 0, 0]
# Or the memory.
rv_nvme ¦ nvme-flush-names-memory ¦ words: [what, 0, 0, 0, 0, 0, 0, 0] ¦ words: [what, 0, 0, at, 0, 0, 0, 0]
# The volumes' area is written with commands longer than what the drive writes whole when its power goes.
rv_nvme ¦ nvme-area-write-any-long ¦     let unit = if slot == AREA_SLOT && kind == WRITE { ¦     let unit = if slot == AREA_SLOT && kind == FLUSH {
# What the namespace says of whole writes is believed though it says that it does not speak of them.
rv_nvme ¦ nvme-unit-unsaid ¦     if features / 2 % 2 != 1 || boundary != 0 { ¦     if boundary != 0 {
# Whole writes are thought to go across the drive's boundaries.
rv_nvme ¦ nvme-unit-across ¦     if features / 2 % 2 != 1 || boundary != 0 { ¦     if features / 2 % 2 != 1 {
# The offset of the first boundary (bytes 42 and 43) is taken for the boundary itself (44 and 45).
rv_nvme ¦ nvme-unit-offset-for-boundary ¦ ABOUT_BOUNDARY) >> 32) % 0x1_0000; ¦ ABOUT_BOUNDARY) >> 16) % 0x1_0000;
# A command writes more than the drive writes whole.
rv_nvme ¦ nvme-unit-one-more ¦         (long + 1) / 8 * 4096⏎ ¦         (long + 8) / 8 * 4096⏎
# The drive's page is read though the drive did not fill it.
rv_nvme ¦ nvme-unit-unlearned ¦     if !line_known(line, drive, 1) {⏎        return 512;⏎    }⏎ ¦
# The area is written to with the larger of the drive's two limits, not the smaller.
rv_nvme ¦ nvme-area-write-past-most ¦     let most = if unit < once { unit } else { once }; ¦     let most = if unit < once { once } else { unit };
# A drive that takes 8 KiB at once is taken for one without a limit.
rv_nvme ¦ nvme-most-ignored ¦         1 => 0x2000, ¦         1 => SLOT_BYTES,
# The drive takes 64 KiB at once, and gets twice that.
rv_nvme ¦ nvme-most-doubled ¦         4 => 0x1_0000, ¦         4 => 0x2_0000,
# A drive that did not say what it takes at once is given commands.
rv_nvme ¦ nvme-most-unlearned ¦ ⏎        || !line_known(&slots.line, drive, 0)⏎ ¦ ⏎
# The area's slot is for machine 0's disk, and a machine's slot can have commands for the volumes' area.
rv_nvme ¦ nvme-slot-any-disk ¦ != (vm == AREA_DISK) { ¦ != (vm == 0) {
# The drive is always asked about its first namespace, and what it says is taken for the area's.
rv_nvme ¦ nvme-identify-first-space ¦     let space = line_place(line, hw, AREA_DISK, 2); ¦     let space = 1;
# What the queue has about the namespace is not what was meant to be asked.
rv_nvme ¦ nvme-identify-sent-other ¦     let said = set_up(hw, line, drive, 4, &of_space); ¦     let said = set_up(hw, line, drive, 4, &about);
# A drive that the area is not on is asked about its namespace.
rv_nvme ¦ nvme-identify-other-drive ¦     if line_place(line, hw, AREA_DISK, 1) != drive + 1 { ¦     if line_place(line, hw, AREA_DISK, 1) == 0 {
# That the drive failed to say what the namespace is goes unseen.
rv_nvme ¦ nvme-identify-failed ¦     if said == WENT_WELL {⏎ ¦     if said != UNANSWERED {⏎
# That it did not answer goes unseen.
rv_nvme ¦ nvme-identify-unanswered ¦     if said == WENT_WELL {⏎ ¦     if said != FAILED {⏎
# What the drive says of itself is taken as known before the last command of its set-up, which may change that.
rv_nvme ¦ nvme-about-before-last ¦     let said = set_up(hw, line, drive, 4, &of_space);⏎    line_learn(line, drive, 0, 0);⏎ ¦     line_learn(line, drive, 0, 0);⏎    let said = set_up(hw, line, drive, 4, &of_space);⏎
# A set-up command that the drive failed counts as done.
rv_nvme ¦ nvme-setup-error-ignored ¦ if done >> 49 == 0 { WENT_WELL } else { FAILED } ¦ if done >> 49 == 0 { WENT_WELL } else { WENT_WELL }
# An answer counts for the command that was waited for, whatever command it names.
rv_nvme ¦ nvme-setup-any-answer ¦             if (done >> 32) % 0x1_0000 != n { ¦             if (done >> 32) % 0x1_0000 > 0xffff {
# The drive's queue number, beside it, is taken for the number of the command.
rv_nvme ¦ nvme-setup-other-number ¦             if (done >> 32) % 0x1_0000 != n { ¦             if (done >> 16) % 0x1_0000 != n {
# A set-up command that took too long counts as done.
rv_nvme ¦ nvme-setup-late-is-done ¦         if past(hw, since, 5000) {⏎            return UNANSWERED;⏎        }⏎        i += 1; ¦         if past(hw, since, 5000) {⏎            return WENT_WELL;⏎        }⏎        i += 1;
# Or counts as failed, so that the next command would be given while this one has no answer.
rv_nvme ¦ nvme-setup-late-is-failed ¦         if past(hw, since, 5000) {⏎            return UNANSWERED;⏎        }⏎        i += 1; ¦         if past(hw, since, 5000) {⏎            return FAILED;⏎        }⏎        i += 1;
# The same after the last look.
rv_nvme ¦ nvme-setup-never-is-failed ¦         i += 1;⏎    }⏎    UNANSWERED⏎ ¦         i += 1;⏎    }⏎    FAILED⏎
# The drive is asked about the namespace whatever became of the command before, for the queue of commands.
rv_nvme ¦ nvme-setup-last-ignored ¦ set_up(hw, line, drive, 3, &commands) != WENT_WELL { ¦ set_up(hw, line, drive, 3, &commands) > WENT_WELL {
# The next command is given whatever became of the one for the number of queues.
rv_nvme ¦ nvme-setup-pairs-ignored ¦ set_up(hw, line, drive, 1, &pairs) == UNANSWERED { ¦ set_up(hw, line, drive, 1, &pairs) > WENT_WELL {
# For just two pages, the command has the address of a list, where that of the second page belongs.
rv_nvme ¦ nvme-two-pages-listed ¦     } else if long <= 8192 { ¦     } else if long < 8192 {
# For three pages, it has the address of the second, where that of a list belongs.
rv_nvme ¦ nvme-three-pages-unlisted ¦     } else if long <= 8192 { ¦     } else if long <= 12288 {
# Before the area's command the drive gets one for the sectors 1024 further on, and nothing goes on after that.
rv_nvme ¦ nvme-area-other-then-hangs ¦     line_send(line, hw, drive, slot, words);⏎ ¦     if slot == AREA_SLOT {⏎        let other = [words[0], 0, 0, words[3], words[4], words[5].wrapping_add(1024), words[6], 0];⏎        line_send(line, hw, drive, slot, &other);⏎        loop {}⏎    }⏎    line_send(line, hw, drive, slot, words);⏎
# The drive is never given the command.
rv_nvme ¦ nvme-not-sent ¦     line_send(line, hw, drive, slot, words);⏎ ¦
# Or not if it is for the volumes' area.
rv_nvme ¦ nvme-area-not-sent ¦     line_send(line, hw, drive, slot, words); ¦     if slot != AREA_SLOT {⏎        line_send(line, hw, drive, slot, words);⏎    }
# A drive still has a command in the slot, and gets another: another slot is looked at for it.
rv_nvme ¦ nvme-sent-twice ¦  || line_has(&slots.line, slot) != 0⏎        || !line_known ¦  || line_has(&slots.line, slot % 31) != 0⏎        || !line_known
# One command counts for all that is left of the request.
rv_nvme ¦ nvme-part-is-rest ¦     slots.part[slot as usize]⏎} ¦     slots.all[slot as usize].wrapping_sub(slots.done[slot as usize])⏎}
# The same, where it is noted.
rv_nvme ¦ nvme-part-noted-as-rest ¦ { 0 } else { (next.words[6] % 0x1_0000 + 1) * 512 }; ¦ { 0 } else { all.wrapping_sub(done) };
# An answer of one drive ends another's command.
rv_nvme ¦ nvme-answer-other-drive ¦ line_has(&slots.line, slot) == drive + 1; ¦ line_has(&slots.line, slot) != 0;
# What is left in the queue from the round before is taken for an answer.
rv_nvme ¦ nvme-answer-from-before ¦ (if line_seen(&slots.line, drive) < ENTRIES { 1 } else { 0 }) ¦ (if line_seen(&slots.line, drive) < ENTRIES { 0 } else { 1 })
# A drive that did not stop is said to have.
rv_nvme ¦ nvme-hung-is-stopped ¦     if stopped { drive } else { DRIVES } ¦     if stopped { drive } else { drive }
# A drive that did not stop is not written down as hung: the next request would be given to it.
rv_nvme ¦ nvme-hung-unwritten ¦ if stopped { NEW } else { HUNG }; ¦ if stopped { NEW } else { WORKS };
# No drive is ever said to be hung, so its machines wait for it for ever.
rv_nvme ¦ nvme-hung-never ¦     drive < DRIVES && slots.state[drive as usize] == HUNG ¦     drive < DRIVES && slots.state[drive as usize] == HUNG && drive >= DRIVES
# A drive that works, or did not start, is said to be hung too.
rv_nvme ¦ nvme-hung-any ¦     drive < DRIVES && slots.state[drive as usize] == HUNG ¦     drive < DRIVES && slots.state[drive as usize] != NEW
# A drive that has stopped at last stays hung.
rv_nvme ¦ nvme-over-still-hung ¦     slots.state[drive as usize] = NEW;⏎    true ¦     slots.state[drive as usize] = HUNG;⏎    true
# A hung drive is given commands.
rv_nvme ¦ nvme-hung-works ¦     state[drive as usize] == WORKS⏎ ¦     state[drive as usize] != DEAD⏎
# A drive that is hung already is told to stop once more, and then counts as set up anew.
rv_nvme ¦ nvme-late-hung-too ¦ 30000)⏎        || slots.state[drive as usize] != WORKS⏎    { ¦ 30000)⏎        || slots.state[drive as usize] == NEW⏎    {
# A drive that the firmware got back is set up again at the next request.
rv_nvme ¦ nvme-stopped-is-new ¦         slots.state[drive as usize] = DEAD; ¦         slots.state[drive as usize] = NEW;
# A request for one drive has the next one, which may be hung, as not used yet: it is set up while it may still reach for its buffers.
rv_nvme ¦ nvme-go-resets-other ¦     hand(&mut slots.line, hw, drive, slot, &next.words); ¦     slots.state[((drive + 1) % DRIVES) as usize] = NEW;⏎    hand(&mut slots.line, hw, drive, slot, &next.words);
# So does the answer of another drive.
rv_nvme ¦ nvme-answer-resets-other ¦     slots.said[slot as usize] = done;⏎    slots.busy[slot as usize] = 0; ¦     slots.said[slot as usize] = done;⏎    slots.state[((drive + 1) % DRIVES) as usize] = NEW;⏎    slots.busy[slot as usize] = 0;
# So does a request for a USB disk.
rv_usb ¦ usb-go-resets-drive ¦     slots.since[slot as usize] = turn;⏎ ¦     slots.since[slot as usize] = turn;⏎    slots.state[0] = 0;⏎
# So does a command of the volumes' area that took too long.
rv_area ¦ area-late-resets-other ¦                 all_over(hw, slots, late);⏎ ¦                 all_over(hw, slots, late);⏎                slots.state[((late + 1) % DRIVES) as usize] = 0;⏎
# Outside the proofs: a drive that was told to stop and did not is not written down as hung, and is used on (that it did not stop is
# what the drive says, which no contract has). tools/test-regress.sh sees it, with a drive that works, does not answer for 30 s and does not stop.
~rv_nvme ¦ nvme-late-not-hung ¦     told_to_stop(&mut slots.state, drive, stopped); ¦     if stopped {⏎        told_to_stop(&mut slots.state, drive, stopped);⏎    }

# ---- rv_usb

# A no-op control, so it survives: a doc comment of rv_usb changes, which shows that its trial can
# pass at all.
~rv_usb ¦ x-baseline-usb ¦ /// Stops the controller, for the firmware to have it back. ¦ /// Stops the controller, so that the firmware has it back.
# A request may end past the machine's partition.
rv_usb ¦ usb-past-end ¦ ⏎        || count > sectors - sector⏎ ¦ ⏎
# A request may start past it.
rv_usb ¦ usb-starts-past ¦ || sector >= sectors⏎ ¦ ⏎
# The sector on the disk is one after what the machine asked for.
rv_usb ¦ usb-next-sector ¦ {⏎    start + sector⏎} ¦ {⏎    start + sector + 1⏎}
# The sector is not moved to the partition, so it is another's.
rv_usb ¦ usb-partition-ignored ¦ {⏎    start + sector⏎} ¦ {⏎    sector⏎}
# The sector is the partition's first, whatever sector was asked for.
rv_usb ¦ usb-always-first-sector ¦ {⏎    start + sector⏎} ¦ {⏎    start⏎}
# The memory is a page further than the slot's buffer.
rv_usb ¦ usb-memory-moved ¦     at + slot_buffer(slot) + done + n * 4096 ¦     at + slot_buffer(slot) + done + n * 4096 + 4096
# A request longer than its slot's buffer is taken.
rv_usb ¦ usb-longer-than-slot ¦ if kind > READ || all > 0x2_0000 || done >= all ¦ if kind > READ || done >= all
# A piece of a request that has nothing left goes on from past its end.
rv_usb ¦ usb-done-ignored ¦ || done >= all || done % 512 != 0 ¦ || done % 512 != 0
# The last piece of a request is taken as a whole page, past what is asked.
rv_usb ¦ usb-last-piece-whole ¦         let this = if left > 4096 { 4096 } else { left }; ¦         let this = 4096;
# A command that failed is taken for a good one.
rv_usb ¦ usb-error-ignored ¦     if good { slot } else { slot + DISK_SLOTS } ¦     slot
# Outside the proofs (devices), so it survives: the controller is not told that an end counts its
# packets anew.
~rv_usb ¦ x-usb-count-kept ¦     say_context(hw, board, 0, 1 << end | (1 | 1 << end) << 32, 0); ¦     say_context(hw, board, 0, 1 << 32, 0);

# ---- rv_state

# A no-op control, so it survives: a doc comment of rv_state changes, which shows that its trial can
# pass.
~rv_state ¦ x-baseline-state ¦ /// The version of the form. ¦ /// Which version of the form this is.

# ---- rv_switch

# A no-op control, so it survives: a doc comment of rv_switch changes, which shows that its trial can
# pass.
~rv_switch ¦ x-baseline-switch ¦ /// How many switches there can be. ¦ /// The most switches that there can be.

# ---- 0.2.0: longer frames, the identity leaf and the shared words' new part

# A frame of a machine that goes to the outside may be as long as one with a tag.
rv_vm ¦ frame-take-legacy-longer ¦     take_frame(hw, layout, turns, vm, to, PLAIN) ¦     take_frame(hw, layout, turns, vm, to, TAGGED)
# A frame longer than one with a tag can be is handed on.
rv_vm ¦ frame-take-wide-longer ¦     if len > TAGGED { 0 } else { len } ¦     len
# A frame without a tag may be given as long as one with a tag.
rv_vm ¦ frame-give-legacy-longer ¦     give_frame(hw, layout, turns, vm, from, len, PLAIN) ¦     give_frame(hw, layout, turns, vm, from, len, TAGGED)
# A frame may be given that is longer than one with a tag.
rv_vm ¦ frame-give-wide-longer ¦     give_frame(hw, layout, turns, vm, from, len, TAGGED) ¦     give_frame(hw, layout, turns, vm, from, len, TAGGED + 1)
# Any length may be given.
rv_vm ¦ frame-give-any ¦     if len > most || !takes( ¦     if !takes(
# Outside the proofs (that a frame was cut), so it survives: the switches get the first 1518 bytes of a longer frame.
# test-regress.sh sees it.
~rv_vm ¦ x-frame-take-wide-cut ¦     if len > TAGGED { 0 } else { len } ¦     if len > TAGGED { TAGGED } else { len }
# The identity leaf says that there is something to know.
rv_vm ¦ identity-not-unavailable ¦         b = if subleaf == 0 { 1 } else { 0 };⏎        c = 0; ¦         b = if subleaf == 0 { 1 } else { 0 };⏎        c = 1;
# An answer to the identity leaf is told to be taken.
rv_vm ¦ identity-answer-taken ¦         a = if subleaf == 0 { 0x6469_7672 } else { 0 }; ¦         a = if subleaf == 0 { 0x6469_7672 } else { 1 };
# The highest leaf is the one before the identity leaf.
rv_vm ¦ identity-leaf-hidden ¦         a = 0x4000_0002;⏎ ¦         a = 0x4000_0001;⏎
# The machine is not told Jailhouse's name, so that Linux does not find its x2APIC.
rv_vm ¦ identity-name-lost ¦         b = 0x6c69_614a; ¦         b = 0x6c69_614b;
# The last owners' words are the job's and the mailboxes'.
rv_vm ¦ bank-owner-past ¦     OWNERS + vm % 64 * 64 + word % 64 ¦     OWNERS + vm % 128 * 64 + word % 64
# The job's last words are the first mailbox's.
rv_vm ¦ bank-job-past ¦     JOB + word % 64 ¦     JOB + word % 128
# The last mailbox goes past the shared words.
rv_vm ¦ bank-mail-past ¦ const MAIL: u64 = 104840; ¦ const MAIL: u64 = 104841;
# Two mailboxes share half of their words.
rv_vm ¦ bank-mail-overlaps ¦     MAIL + k % 64 * 256 + word % 256 ¦     MAIL + k % 64 * 128 + word % 256

# ---- rv_nic

# What comes goes to buffers that run into those of the frames to send.
rv_nic ¦ nic-taken-buffers-moved ¦ const TAKEN: u64 = 0x46_3000; ¦ const TAKEN: u64 = 0x46_4000;

# A no-op control, so it survives: a doc comment of rv_nic changes, which shows that its trial can
# pass.
~rv_nic ¦ x-baseline-nic ¦ /// Stops the card, for the firmware to have it back. ¦ /// Stops the card, so that the firmware has it back.
# A frame as long as the card says, however long, is copied and given on.
rv_nic ¦ nic-length-unchecked ¦ let good = bit(state, 1) && len <= 1514; ¦ let good = bit(state, 1);
# A frame to send may be of any length.
rv_nic ¦ nic-send-any-length ¦ if len == 0 || len > 1514 || !nic_free(hw) { ¦ if len == 0 || !nic_free(hw) {
# The buffers of the last places lie past the shared memory's end.
rv_nic ¦ nic-send-buffers-moved ¦ const SENT: u64 = 0x48_3000; ¦ const SENT: u64 = 0x4a_3000;
# The table of the addresses for many has more entries than there are registers mapped.
rv_nic ¦ nic-registers-past ¦     while i < 128 {⏎        hw_nic_put(hw, MTA + i * 4, 0); ¦     while i < 0x1_0000 {⏎        hw_nic_put(hw, MTA + i * 4, 0);
# Outside the proofs (devices), so it survives: the card never receives.
~rv_nic ¦ x-nic-never-on ¦     hw_nic_put(hw, RCTL, 0x0400_8012);⏎ ¦
# ---- rv_vm

# A no-op control, so it survives: a doc comment of rv_vm changes, which shows that its trial can
# pass.
~rv_vm ¦ x-baseline-vm ¦ /// Waits about `count` ms. ¦ /// Waits for `count` ms or so.
# A machine is entered though its VMCS was not made ready.
rv_vm ¦ vm-entered-not-ready ¦     hw_slot_load(hw, slot);⏎    if !become_vm(hw, config, layout, base, size, 0) { ¦     hw_slot_load(hw, slot);⏎    let _ = become_vm(hw, config, layout, base, size, 0);⏎    if false {
# A machine whose state could not be put back is entered.
rv_vm ¦ vm-load-ignored ¦ || !load(hw, &mut saved, regs, config, layout, base, size, chosen) { ¦ || (!load(hw, &mut saved, regs, config, layout, base, size, chosen) && false) {
# The processor may not take the XCR0 that a virtual processor had.
rv_vm ¦ vm-xcr0-unchecked ¦ if !xcr0_fits(regs.xcr0, config.xcr0_may) { ¦ if false {
# Another virtual processor's state goes to fields that are not the guest's own.
rv_vm ¦ vm-restores-wrong-field ¦ if hw_vmwrite(hw, field, fitted(field, value)) != 0 { ¦ if hw_vmwrite(hw, 0x4002, fitted(field, value)) != 0 {
# A segment's rights go back with bits that an entry refuses.
rv_vm ¦ vm-rights-unmasked ¦     value & 0x1_f0ff⏎ ¦     value⏎
# After a switch the machine is resumed, though its VMCS is clear.
rv_vm ¦ vm-switch-resumes ¦ loaded = chosen;⏎            launched = 0; ¦ loaded = chosen;⏎            launched = 1;
# The machine is launched again instead of resumed.
rv_vm ¦ vm-launched-twice ¦         launched = 1;⏎ ¦
# An entry that failed for the machine's state counts as an exit.
rv_vm ¦ vm-failed-entry-goes-on ¦ if bit(reason, 31) { ¦ if false {
# An exit that was not handled goes on.
rv_vm ¦ vm-stop-goes-on ¦ if stop != 0 {⏎            loaded = SLOTS; ¦ if false {⏎            loaded = SLOTS;
# An I/O instruction is not gone past, but ends as handled.
rv_vm ¦ vm-io-failed-skip ¦     let status = go_past(hw, config);⏎    if status != 0 {⏎        return status;⏎    }⏎    if bit(qualification, 4) { ¦     let _ = go_past(hw, config);⏎    if bit(qualification, 4) {
# Linux's memory is written past its end.
rv_vm ¦ vm-poke-past-end ¦ if to < size && i < size - to { ¦ if to <= size {
# Linux may be longer than the room for it.
rv_vm ¦ vm-linux-too-long ¦ || linux - setup > initrd_at - 0x300_0000 ¦
# The file system may be longer than the machine's memory.
rv_vm ¦ vm-initrd-too-long ¦ || initrd > top ¦
# A disk's request may reach past the end of the machine's memory.
rv_vm ¦ vm-disk-past-end ¦ (what == FROM_BUFFER) || at >= size || len > size - at || ¦ (what == FROM_BUFFER) || at >= size ||
# Or past the end of the buffer that it goes through.
rv_vm ¦ vm-disk-past-buffer ¦ || len > most - bytes { ¦ {
# A received frame may reach past the end of the machine's memory.
rv_vm ¦ vm-frame-past-end ¦         if count > size - at {⏎            count = size - at;⏎        }⏎        hw_vm_buffer ¦         hw_vm_buffer
# The machine's range is not checked again before its disk is served.
rv_vm ¦ vm-disk-range-unchecked ¦             && vm_fits(layout, base, size)⏎        {⏎            let now = epoch(hw, vm); ¦         {⏎            let now = epoch(hw, vm);
# The same for a machine on an NVMe drive.
rv_vm ¦ vm-drive-range-unchecked ¦                 && vm_fits(layout, base, size)⏎            {⏎                if drive_take( ¦             {⏎                if drive_take(
# The end of a request on an NVMe drive writes to a range that is not checked again.
rv_vm ¦ vm-slot-end-unchecked ¦ if slot_live(hw, slots, slot) && vm_fits(layout, base, size) { ¦ if slot_live(hw, slots, slot) {
# An interrupt for one of the machine's processors goes to all of them.
rv_vm ¦ vm-any-target ¦ to == i || to == 0xffff_ffff ¦ to == to
# Outside the proofs, so it survives: the first virtual processor of a real one keeps it for ever.
# No contract speaks of time.
~rv_vm ¦ x-vm-no-turns ¦ if loaded < SLOTS && now < until && runnable(local, loaded) { ¦ if loaded < SLOTS && runnable(local, loaded) {
# Outside the proofs (devices), so it survives: the serial port says that there is no input.
~rv_vm ¦ x-vm-no-input ¦ if has_input(hw, vm) { 0x61 } else { 0x60 } ¦ 0x60
# The machine's memory is not cleared before Linux goes in. It has nothing of another machine then
# (`Rv.Share.nothing_left`), but may have what the firmware left, or what the machine itself did when it last ran.
rv_vm ¦ vm-not-cleared ¦     hw_vm_zero(hw, layout, base, size);⏎    // "HdrS" ¦     // "HdrS"

# ---- Which processor has which machine, and that machine's memory (`Rv.Share`)

# The race that this proof found: a machine was written before the processor had said that it has it, so
# that the shell could take it back, and give its memory to another, in between.
rv_vm ¦ share-load-before-claim ¦     if order != 0 && hw_claim(hw, slot, order) != 0 {⏎        set_own(local, slot, OWN_ORDER, order);⏎        fresh(hw, local, saved, layout, slot, order); ¦     if order != 0 {⏎        set_own(local, slot, OWN_ORDER, order);⏎        fresh(hw, local, saved, layout, slot, order);⏎        let _ = hw_claim(hw, slot, order);
# The order is announced, but not whether it still stood.
rv_vm ¦ share-claim-unchecked ¦     if order != 0 && hw_claim(hw, slot, order) != 0 { ¦     if order != 0 {⏎        let _ = hw_claim(hw, slot, order);
# A new machine is taken while the old one is still held.
rv_vm ¦ share-claim-over-another ¦     hw_release(hw, slot);⏎    // Whoever ¦     // Whoever
# A machine runs with the memory of machine 0.
rv_vm ¦ share-enters-other-memory ¦             base = hw_held_base(hw, chosen); ¦             base = hw_vm_at(hw, 0);
# It is another place that is looked at.
rv_vm ¦ share-enters-other-place ¦             if hw_held(hw, chosen) == 0 { ¦             if hw_held(hw, 0) == 0 {
# The machine is let go right before it is entered.
rv_vm ¦ share-released-early ¦         let cycles = cycles_for(&local, chosen, until, now); ¦         let cycles = cycles_for(&local, chosen, until, now);⏎        hw_release(hw, chosen);
# A start that failed says that the machine is idle, though a processor did not let go of it.
rv_vm ¦ share-start-stuck-is-idle ¦ if stop(hw, vm) { TOO_FEW } else { STUCK } ¦ if stop(hw, vm) { TOO_FEW } else { TOO_FEW }
# The shell does not wait until the processors have let go.
rv_vm ¦ share-stop-does-not-wait ¦     if cpu < 512 {⏎        return false;⏎    }⏎    if !forgo ¦     if !forgo
# The last place of each processor is not looked at.
rv_vm ¦ share-stop-skips-place ¦     while slot < SLOTS {⏎        if hw_left( ¦     while slot < 15 {⏎        if hw_left(
# It looks for machine 0, whichever is to stop.
rv_vm ¦ share-stop-other-machine ¦ if hw_left(hw, vm, cpu, slot) == 0 { ¦ if hw_left(hw, 0, cpu, slot) == 0 {
# The processor is given another machine than the one that was started.
rv_vm ¦ share-place-other-machine ¦ hw_offer(hw, vm, best, slot, k + 256 * count); ¦ hw_offer(hw, 63 - vm, best, slot, k + 256 * count);
# A machine starts with other memory than the shell gave it.
rv_vm ¦ share-start-other-memory ¦     hw_settle(hw, vm, base, size); ¦     hw_settle(hw, vm, base, size + 4096);
# A machine that was cleared still has its memory.
rv_vm ¦ share-wipe-keeps-memory ¦     hw_vm_retire(hw, layout, base, size, vm);⏎ ¦     hw_settle(hw, vm, base, size);⏎
# The memory of a machine is taken away, but not cleared.
rv_vm ¦ clear-taken-as-it-is ¦     hw_vm_retire(hw, layout, base, size, vm);⏎ ¦     hw_settle(hw, vm, 0, 0);⏎
# All but the last page of it is cleared.
rv_vm ¦ clear-not-all ¦     hw_vm_retire(hw, layout, base, size, vm);⏎ ¦     hw_vm_retire(hw, layout, base, size - 0x20_0000, vm);⏎
# The memory of machine 0 is cleared in place of it.
rv_vm ¦ clear-other-machine ¦     hw_vm_retire(hw, layout, base, size, vm);⏎ ¦     hw_vm_retire(hw, layout, base, size, 0);⏎
# `boot` gives the machines' memory away and clears none.
rv_shell ¦ clear-boot-anyway ¦             wipe(hw, layout, i as u64);⏎ ¦ 
# It clears no machine that was stopped before.
rv_shell ¦ clear-boot-only-running ¦         if vms.state[i] != ABSENT {⏎            wipe( ¦         if vms.state[i] == RUNNING {⏎            wipe(
# A frame that came goes to the memory of the machine after the one that it is for.
rv_vm ¦ share-frame-to-other ¦     let base = hw_vm_at(hw, vm % 64);⏎    let size = hw_vm_long(hw, vm % 64);⏎    if len > most ¦     let base = hw_vm_at(hw, (vm + 1) % 64);⏎    let size = hw_vm_long(hw, (vm + 1) % 64);⏎    if len > most
# A frame is read in the memory of the next machine. In place of the row of this name: a machine has a card now without a real one.
rv_vm ¦ share-frame-from-other ¦     let base = hw_vm_at(hw, vm % 64);⏎    let size = hw_vm_long(hw, vm % 64);⏎    if !takes(hw, vm) || !vm_fits(layout, base, size) {⏎        return 0; ¦     let base = hw_vm_at(hw, (vm + 1) % 64);⏎    let size = hw_vm_long(hw, (vm + 1) % 64);⏎    if !takes(hw, vm) || !vm_fits(layout, base, size) {⏎        return 0;
# The disks' requests of every machine are served in the memory of machine 0.
rv_vm ¦ share-disk-other-memory ¦             let base = hw_vm_at(hw, vm % 64);⏎            let size = hw_vm_long(hw, vm % 64);⏎            if has_partition(disks, hw, vm) && placed( ¦             let base = hw_vm_at(hw, 0);⏎            let size = hw_vm_long(hw, 0);⏎            if has_partition(disks, hw, vm) && placed(
# The shell lists a machine as stopped that a processor did not let go of.
rv_shell ¦ share-stop-ignored ¦     } else if rv_vm::stop(hw, number) { ¦     } else if rv_vm::stop(hw, number) || true {
# The same where a start failed.
rv_shell ¦ share-stuck-is-stopped ¦         mark(vms, slot, RUNNING);⏎        keep_shut(wires, number); ¦         mark(vms, slot, STOPPED);⏎        keep_shut(wires, number);
# A machine starts 2 MiB past the memory that the table has for it.
rv_shell ¦ share-start-wrong-memory ¦ rv_vm::start(hw, layout, number, base * 0x10_0000, ¦ rv_vm::start(hw, layout, number, (base + 2) * 0x10_0000,
# A deleted machine keeps its memory, which the next one gets as well.
rv_shell ¦ share-delete-not-cleared ¦     wipe(hw, layout, number);⏎    if remove( ¦     if remove(
# The shell works on a processor other than its own.
ratvisor ¦ share-shell-anywhere ¦ if reason == EXIT_VMCALL && bsp && shell.open { ¦ if reason == EXIT_VMCALL && shell.open {

# ---- What is asked is what is done, from the caller on

# The guest's CPUID was answered, but it finds another answer when it goes on.
ratvisor ¦ ask-answer-changed-after ¦ &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed);⏎        if stop != 0 {⏎            return stop;⏎        } ¦ &mut turns, reason % 0x1_0000, bsp, &mut typed, &mut owed);⏎        if stop != 0 {⏎            return stop;⏎        }⏎        if reason % 0x1_0000 == 10 { regs.rax = 0; }
# The same, right before the guest is entered.
ratvisor ¦ ask-answer-changed-before ¦         if enter(hw, regs, ¦         if launched == 1 { regs.rax = 0; }⏎        if enter(hw, regs,
# A VMCALL on the bootstrap processor counts as handled where the shell is closed.
ratvisor ¦ ask-vmcall-closed-shell ¦     if reason == EXIT_VMCALL && bsp && shell.open { ¦     if reason == EXIT_VMCALL && bsp && !shell.open { return 0; }⏎    if reason == EXIT_VMCALL && bsp && shell.open {
# A request that is not at the start of the disk goes to the start.
rv_nvme ¦ ask-nvme-first-sector ¦     let first = slots.sector[slot as usize]; ¦     let first = 0;
# One sector of a request is read, however many it has.
rv_nvme ¦ ask-nvme-one-sector ¦     let all = slots.all[slot as usize]; ¦     let all = 512;
# The second part of a request starts where the first did.
rv_nvme ¦ ask-nvme-part-again ¦ sector = first + done / 512; ¦ sector = first;
# Every 4 KiB of a USB request are the first.
rv_usb ¦ ask-usb-piece-again ¦ slot_buffer(slot) + done + n * 4096 ¦ slot_buffer(slot) + done
# The USB command is for one sector.
rv_usb ¦ ask-usb-one-sector ¦ second: sectors_second(at, count) ¦ second: sectors_second(at, 1)
# It writes where it is to read, and the other way round.
rv_usb ¦ ask-usb-write-for-read ¦ sectors_first(at, count, kind != READ) ¦ sectors_first(at, count, kind == READ)
# The sector's bytes are wrong.
rv_usb ¦ ask-usb-bytes-lost ¦ result = result << 8 | left % 256; ¦ result = left % 256;
# All frames to send are in one buffer.
rv_nic ¦ ask-nic-one-send-buffer ¦     SENT + place * 2048⏎ ¦     SENT⏎
# All frames that come go to one buffer.
rv_nic ¦ ask-nic-one-take-buffer ¦     TAKEN + place * 2048⏎ ¦     TAKEN⏎
# `vm delete 1` deletes machine 0.
rv_shell ¦ ask-delete-other ¦ shell.told = delete(hw, layout, &mut shell.vms, target); ¦ shell.told = delete(hw, layout, &mut shell.vms, 0);
# `vm start 1` starts machine 2.
rv_shell ¦ ask-start-other ¦ start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target, forgotten); ¦ start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target + 1, forgotten);
# `vm stop 1` stops machine 0.
rv_shell ¦ ask-stop-other ¦ stop_vm(hw, &mut shell.vms, target); ¦ stop_vm(hw, &mut shell.vms, 0);
# A typed number is read as if it were octal.
rv_shell ¦ ask-number-octal ¦ value * 10 + (byte ¦ value * 8 + (byte
# `vm stop` looks at the wrong word, and stops nothing.
rv_shell ¦ ask-stop-nothing ¦ stop_vm(hw, &mut shell.vms, target); ¦ stop_vm(hw, &mut shell.vms, second);

# ---- The same, at the last step before the hardware or the machine's memory

# The guest gets another RAX than the exit's handler gave, right at the entry, and is given its own back
# if the entry is refused, so that nothing shows.
ratvisor ¦ last-entry-other-rax ¦     hw_vmenter(hw, regs, launched, config, layout, launch)⏎} ¦     let saved = regs.rax;⏎    if launched == 1 { regs.rax = 0; }⏎    let result = hw_vmenter(hw, regs, launched, config, layout, launch);⏎    if result != 0 { regs.rax = saved; }⏎    result⏎}
# A virtual processor goes on with the vector registers and MSRs of the one in place 0.
rv_vm ¦ last-context-other-place ¦ hw_slot_load(hw, slot) ¦ hw_slot_load(hw, 0)
# What the processor has of a virtual processor is kept as that of the one in place 0.
rv_vm ¦ last-context-kept-elsewhere ¦ keep_registers(saved, regs, slot);⏎    hw_slot_keep(hw, slot, regs) ¦ keep_registers(saved, regs, slot);⏎    hw_slot_keep(hw, 0, regs)
# A disk request that ended is taken for one of machine 0.
rv_vm ¦ last-disk-end-other-machine ¦     let vm = slots.vm[slot as usize] % 64;⏎    let base ¦     let vm = 0;⏎    let base
# It is taken for the machine's request in slot 0.
rv_vm ¦ last-disk-end-other-request ¦ let head = slots.head[slot as usize]; ¦ let head = slots.head[0];
# The end of a request names the descriptor after the one that the machine sent.
rv_vm ¦ told-other-head ¦ entry, head % 0x1_0000_0000 + ¦ entry, (head + 1) % 0x1_0000_0000 +
# It gives one byte too few as written.
rv_vm ¦ told-short ¦ bytes % 0x1_0000_0000 * 0x1_0000_0000); ¦ bytes.saturating_sub(1) % 0x1_0000_0000 * 0x1_0000_0000);
# It goes to the place in the ring after the next.
rv_vm ¦ told-other-place ¦ let entry = rings + 4100 + used % PLACES * 8; ¦ let entry = rings + 4100 + (used + 1) % PLACES * 8;
# The machine is told that two requests more have ended.
rv_vm ¦ told-one-too-many ¦ let next = (used + 1) % 0x1_0000; ¦ let next = (used + 2) % 0x1_0000;
# The machine sees that a request ended before it can read which.
rv_vm ¦ told-index-first ¦     hw_vm_put64(hw, layout, base, size, entry, head % 0x1_0000_0000 + bytes % 0x1_0000_0000 * 0x1_0000_0000);⏎    let next = (used + 1) % 0x1_0000;⏎    turns.used[i as usize] = next;⏎    hw_vm_put16(hw, layout, base, size, rings + 4098, next); ¦     let next = (used + 1) % 0x1_0000;⏎    turns.used[i as usize] = next;⏎    hw_vm_put16(hw, layout, base, size, rings + 4098, next);⏎    hw_vm_put64(hw, layout, base, size, entry, head % 0x1_0000_0000 + bytes % 0x1_0000_0000 * 0x1_0000_0000);
# The machine is told that a request that failed went well.
rv_vm ¦ told-status-good ¦ hw_vm_say(hw, layout, base, size, last, status as u8);⏎    }⏎    ring_done(hw, layout, turns, base, size, vm, DISK, ¦ hw_vm_say(hw, layout, base, size, last, 0);⏎    }⏎    ring_done(hw, layout, turns, base, size, vm, DISK,
# The status is not written.
rv_vm ¦ told-no-status ¦     if last < size {⏎        hw_vm_say(hw, layout, base, size, last, status as u8);⏎    }⏎    ring_done(hw, layout, turns, base, size, vm, DISK, ¦     if last < size && size == 0 {⏎        hw_vm_say(hw, layout, base, size, last, status as u8);⏎    }⏎    ring_done(hw, layout, turns, base, size, vm, DISK,
# A request that was taken ends twice.
rv_vm ¦ told-twice ¦     ring_done(hw, layout, turns, base, size, vm, DISK, rings, head, anew, bytes); ¦     ring_done(hw, layout, turns, base, size, vm, DISK, rings, head, anew, bytes);⏎    ring_done(hw, layout, turns, base, size, vm, DISK, rings, head, anew, bytes);
# An interrupt that is due is held back while the guest blocks NMIs.
rv_vm ¦ due-nmi-blocks ¦ open && blocking & 3 == 0 && ¦ open && blocking == 0 &&
# One of the class right above the task priority is held back.
rv_vm ¦ due-next-class ¦ && vector / 16 > priority / 16 { vector } ¦ && vector / 16 > priority / 16 + 1 { vector }
# None is given while anything at all is in service.
rv_vm ¦ due-only-idle ¦ vector / 16 > served / 16 && ¦ served == 0 &&
# One that was given waits still, and is given again.
rv_vm ¦ due-given-again ¦         mark(local, slot, OWN_WAITING, vector, false);⏎        mark( ¦         mark(
# With it, the one before it in the table begins to wait.
rv_vm ¦ due-one-more ¦         mark(local, slot, OWN_SERVED, vector, true); ¦         mark(local, slot, OWN_SERVED, vector, true);⏎        mark(local, slot, OWN_WAITING, vector - 1, true);
# None is given in a turn of no time.
rv_vm ¦ due-no-time ¦ && !bit(event, 31);⏎    let window ¦ && !bit(event, 31) && cycles != 0;⏎    let window
# The place after the next in the ring is taken for the next.
rv_vm ¦ next-other-entry ¦ rings + (2052 + seen % PLACES * 2)) ¦ rings + (2054 + seen % PLACES * 2))
# A request is taken where the driver has put none.
rv_vm ¦ next-none-there ¦ size, rings + 2050) == seen { ¦ size, rings + 2050) == seen + 1 {
# The header is taken to be where the request's second descriptor says.
rv_vm ¦ next-other-descriptor ¦ let anew = ring_age(turns, vm, DISK);⏎    let low = ask_four(hw, layout, base, size, rings + head * 16); ¦ let anew = ring_age(turns, vm, DISK);⏎    let low = ask_four(hw, layout, base, size, rings + (head + 1) * 16);
# The upper half of the header's address is taken from the descriptor's length.
rv_vm ¦ next-header-half ¦ let anew = ring_age(turns, vm, DISK);⏎    let low = ask_four(hw, layout, base, size, rings + head * 16);⏎    let high = ask_four(hw, layout, base, size, rings + head * 16 + 4); ¦ let anew = ring_age(turns, vm, DISK);⏎    let low = ask_four(hw, layout, base, size, rings + head * 16);⏎    let high = ask_four(hw, layout, base, size, rings + head * 16 + 8);
# The end of a frame that a machine sent names another descriptor.
rv_vm ¦ next-sent-other ¦ SENT, rings, head, anew, 0); ¦ SENT, rings, head + 1, anew, 0);
# The end of a frame that a machine got names another descriptor.
rv_vm ¦ next-got-other ¦ NET, rings, head, anew, done); ¦ NET, rings, head + 1, anew, done);
# A machine is told of a longer frame than it got.
rv_vm ¦ next-got-longer ¦ NET, rings, head, anew, done); ¦ NET, rings, head, anew, done + 1514);
# The next descriptor of a request is taken to be the one after this in the ring.
rv_vm ¦ walk-next-in-ring ¦             bytes += len;⏎        }⏎        place = more / 0x1_0000 % PLACES; ¦             bytes += len;⏎        }⏎        place = (place + 1) % PLACES;
# The descriptors of a request are taken from the ring's first place on.
rv_vm ¦ walk-from-first ¦ rings + place * 16);⏎        let at = part.at;⏎        let len ¦ rings + i * 16);⏎        let at = part.at;⏎        let len
# A part's data is taken from half of its address.
rv_vm ¦ walk-other-address ¦ base, size, at, from + bytes, len, what == FROM_BUFFER); ¦ base, size, at / 2, from + bytes, len, what == FROM_BUFFER);
# Only half of each part is copied.
rv_vm ¦ walk-half-part ¦ base, size, at, from + bytes, len, what == FROM_BUFFER); ¦ base, size, at, from + bytes, len / 2, what == FROM_BUFFER);
# The request's descriptors are taken from its second on.
rv_vm ¦ walk-start-late ¦ let mut bytes: u64 = 0;⏎    let mut place = head % PLACES; ¦ let mut bytes: u64 = 0;⏎    let mut place = (head + 1) % PLACES;
# The status goes one byte further than the last descriptor says.
rv_vm ¦ walk-status-further ¦ *last = at; ¦ *last = at.wrapping_add(1);
# A descriptor's flags are read where its length is.
rv_vm ¦ walk-flags-of-length ¦ let more = ask_four(hw, layout, base, size, at + 12); ¦ let more = ask_four(hw, layout, base, size, at + 8);
# A frame goes to half of the address that the driver gave.
rv_vm ¦ walk-frame-address ¦ base, size, at, from + done, count, to_vm); ¦ base, size, at / 2, from + done, count, to_vm);
# A frame's part is taken to be as long as there is still to copy, whatever its descriptor says.
rv_vm ¦ walk-frame-longer ¦ let mut count = if there < len - done { there } else { len - done }; ¦ let mut count = len - done;
# The next part of a frame is taken to be the one after this in the ring.
rv_vm ¦ walk-frame-next ¦             return done;⏎        }⏎        place = more / 0x1_0000 % PLACES; ¦             return done;⏎        }⏎        place = (place + 1) % PLACES;
# A disk request's data is copied whichever way its descriptors are for.
rv_vm ¦ way-data-unchecked ¦ writes != (what == FROM_BUFFER) ¦ writes != writes
# A read's data goes only to parts that the device may not write.
rv_vm ¦ way-data-turned ¦ writes != (what == FROM_BUFFER) ¦ writes == (what == FROM_BUFFER)
# Whether the device may write to a part of a request is taken from another flag.
rv_vm ¦ way-other-flag ¦ let writes = bit(more, 1); ¦ let writes = bit(more, 2);
# The status goes to the last descriptor even if that is not for the device to write.
rv_vm ¦ way-status-anyway ¦             if i == 0 || !writes || len == 0 {⏎                return ¦             if i == 0 || !writes || len == 0 {⏎                *last = at;⏎                return
# Whether the device may write to a part of a frame is taken from another flag.
rv_vm ¦ way-frame-other-flag ¦ bit(more, 1) != to_vm ¦ bit(more, 2) != to_vm
# A reset of a ring by its driver is not noticed.
rv_vm ¦ turn-reset-unseen ¦     let i = turn(vm, ring);⏎    if came != 0 { ¦     let i = turn(vm, ring);⏎    if came / 2 != 0 {
# After a reset, only the place of the requests given back begins anew.
rv_vm ¦ turn-reset-half ¦         turns.seen[i as usize] = 0;⏎        turns.used[i as usize] = 0; ¦         turns.used[i as usize] = 0;
# A driver's reset of a ring is not told to the shell's processor.
rv_vm ¦ anew-not-told ¦     hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 1); ¦     hw_word_put(hw, vcpu(vm, ring, RING_ANEW), 1);
# What is told is what says that there was no reset.
rv_vm ¦ anew-told-none ¦     hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 1); ¦     hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 0);
# It is told of the next ring.
rv_vm ¦ anew-next-ring ¦     hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 1); ¦     hw_word_tell(hw, vcpu(vm, ring + 1, RING_ANEW), 1);
# A reset of the network's card has only one of its two rings begin anew.
rv_vm ¦ anew-sent-forgotten ¦             if dev == NET {⏎                ring_reset(hw, vm, SENT); ¦             if dev == DISK {⏎                ring_reset(hw, vm, SENT);
# Whether a ring was reset is read, but not taken out, so that it begins anew at each request.
rv_vm ¦ anew-not-taken ¦     let came = hw_word_take(hw, vcpu(vm, ring, RING_ANEW));⏎    refresh(turns, vm, ring, came);⏎    if came != 0 {⏎        return PLACES; ¦     let came = hw_word_get(hw, vcpu(vm, ring, RING_ANEW));⏎    refresh(turns, vm, ring, came);⏎    if came != 0 {⏎        return PLACES;
# A reset that is seen when a request is given back is taken out, and then forgotten.
rv_vm ¦ anew-lost ¦     let came = hw_word_take(hw, vcpu(vm, ring, RING_ANEW));⏎    refresh(turns, vm, ring, came);⏎    ring_age(turns, vm, ring) == anew ¦     let came = hw_word_take(hw, vcpu(vm, ring, RING_ANEW));⏎    refresh(turns, vm, ring, 0);⏎    ring_age(turns, vm, ring) == anew
# It is taken out of another ring's word, whose reset is lost.
rv_vm ¦ anew-from-disk ¦     let came = hw_word_take(hw, vcpu(vm, ring, RING_ANEW));⏎    refresh(turns, vm, ring, came);⏎    if came != 0 {⏎        return PLACES; ¦     let came = hw_word_take(hw, vcpu(vm, DISK, RING_ANEW));⏎    refresh(turns, vm, ring, came);⏎    if came != 0 {⏎        return PLACES;
# Outside the proofs, so it survives: the rings of a machine that starts do not begin anew. The words that `start` clears
# are not written down, so no contract speaks of them.
~rv_vm ¦ x-anew-start ¦ if word % 8 == RING_ANEW { 1 } else { 0 } ¦ if word % 8 == RING_ANEW { 0 } else { 0 }
# The rings of the disk and of what a machine receives share a place.
rv_vm ¦ turn-shared ¦ if ring == DISK { 0 } else if ring == NET { 1 } else { 2 } ¦ if ring == DISK { 0 } else if ring == NET { 0 } else { 2 }
# A machine shares its rings' places with the next.
rv_vm ¦ turn-next-machine ¦ { vm % 64 * 3 + if ring == DISK ¦ { vm % 63 * 3 + if ring == DISK
# A request is passed over.
rv_vm ¦ turn-skips ¦     turns.seen[i as usize] = (seen + 1) % 0x1_0000; ¦     turns.seen[i as usize] = (seen + 2) % 0x1_0000;
# A request is taken again and again.
rv_vm ¦ turn-again ¦     turns.seen[i as usize] = (seen + 1) % 0x1_0000; ¦     turns.seen[i as usize] = seen;
# A place in the ring of used ones is left out.
rv_vm ¦ turn-used-skips ¦     let used = turns.used[i as usize] % 0x1_0000; ¦     let used = (turns.used[i as usize] + 1) % 0x1_0000;
# Giving a request back moves the place of those taken.
rv_vm ¦ turn-used-is-seen ¦     turns.used[i as usize] = next; ¦     turns.used[i as usize] = next;⏎    turns.seen[i as usize] = next;
# A machine's processors are told that it has one more than `create` was given.
rv_vm ¦ count-one-more ¦ hw_offer(hw, vm, best, slot, k + 256 * count); ¦ hw_offer(hw, vm, best, slot, k + 256 * (count + 1));
# A processor of a machine takes its own number for how many there are.
rv_vm ¦ count-own-number ¦     let count = order / 0x1_0000;⏎ ¦     let count = order / 0x100 % 0x100;⏎
# An interrupt for all but the sender misses the machine's last processor.
rv_vm ¦ count-send-misses-last ¦ send(hw, vm, k, count, value); ¦ send(hw, vm, k, count.saturating_sub(1), value);
# CPUID says that a machine has one processor.
rv_vm ¦ count-cpuid-one ¦ else if subleaf == 1 { count as u32 } ¦ else if subleaf == 1 { 1 }
# CPUID gives each processor the number 0 in leaf 0xb.
rv_vm ¦ count-cpuid-number ¦         d = (k % 64) as u32; ¦         d = 0;
# The count goes to a handler as that of the machine with one processor more.
rv_vm ¦ count-handler-more ¦ order / 0x100 % 64, count_in(order), slot, reason ¦ order / 0x100 % 64, count_in(order + 0x1_0000), slot, reason
# The machine gets what was read for the request in slot 0.
rv_vm ¦ last-disk-end-other-data ¦ FROM_BUFFER, data_of(slot), most, &mut last); ¦ FROM_BUFFER, data_of(0), most, &mut last);
# A request is written down as machine 0's.
rv_vm ¦ last-disk-recorded-for-other ¦ slots.vm[slot as usize] = request.vm; ¦ slots.vm[slot as usize] = 0;
# The drive is asked for the start of the machine's disk, whatever the request says.
rv_nvme ¦ last-nvme-first-sector ¦ start, sectors, first, all, done, most, at); ¦ start, sectors, 0, all, done, most, at);
# The data of every part of a request to a USB disk is that of the first.
rv_usb ¦ last-usb-first-data ¦ second: sectors_second(at, count), long, len, done } ¦ second: sectors_second(at, count), long, len, done: 0 }
# A USB disk is told to read, but the data goes the other way.
rv_usb ¦ last-usb-other-way ¦ give_slot(hw, bells, slots, from, device, &ask, slot, kind == READ); ¦ give_slot(hw, bells, slots, from, device, &ask, slot, kind != READ);
# Each place in the card's ring sends what is in the first one's buffer.
rv_nic ¦ last-nic-first-buffer ¦ sent_at(place, len) ¦ sent_at(0, len)
# Each frame is sent from the first buffer, though the place is another.
rv_nic ¦ nic-first-buffer-inside ¦ point(hw, place, at + to); ¦ point(hw, place, at + SENT);
# The card is told of the first frame's place for each.
rv_nic ¦ hand-point-address ¦     hw_buffer_put64(hw, SENDS + place * 16, address); ¦     hw_buffer_put64(hw, SENDS + place * 16, address - place * 2048);
# The card is lent memory that is not the buffer's for what comes.
rv_nic ¦ hand-nic-lend ¦     lend(hw, place, at + taken_at(place)); ¦     lend(hw, place, taken_at(place));
# It is told that its ring is somewhere else.
rv_nic ¦ hand-nic-ring ¦ ring_start(hw, TAKE_RING, at + TAKES); ¦ ring_start(hw, TAKE_RING, TAKES);
# A frame for one machine goes to machine 0.
rv_net ¦ last-frame-to-machine-0 ¦     net_give(hw, layout, turns, vm, from, len)⏎} ¦     net_give(hw, layout, turns, 0, from, len)⏎}
# `vm start` stops a machine.
rv_shell ¦ last-start-stops ¦ start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target, forgotten); ¦ stop_vm(hw, &mut shell.vms, target);
# `vm list` stops machine 0.
rv_shell ¦ last-list-stops ¦         list(hw, &shell.vms, disks, &shell.wires.graph, &shell.job); ¦         shell.told = stop_vm(hw, &mut shell.vms, 0);
# A connection from outside, over IPv4, goes to machine 0, whichever the way in is to.
rv_net ¦ last-way-in-to-0 ¦ let vm = found / 0x1_0000_0000 % 64;⏎                let what = what_of( ¦ let vm = 0;⏎                let what = what_of(
# Over IPv6.
rv_net ¦ last-way-in-six-to-0 ¦ let vm = found / 0x1_0000_0000 % 64;⏎            let host ¦ let vm = 0;⏎            let host
# `net forward` leads to the machine after the one that was typed.
rv_net ¦ last-way-to-next-machine ¦ inner * 0x1_0000 + vm % 64 * 0x1_0000_0000; ¦ inner * 0x1_0000 + (vm + 1) % 64 * 0x1_0000_0000;
# The ways in to a machine that is deleted stay, but for the first.
rv_net ¦ last-ways-stay ¦     while i < 64 {⏎        if ways.ways[i as usize] / ¦     while i < 1 {⏎        if ways.ways[i as usize] /
# The shell gives `net forward` the numbers the other way round.
rv_shell ¦ last-forward-swapped ¦ forward(&mut shell.ways, first, target, third) ¦ forward(&mut shell.ways, target, first, third)
# A virtual processor goes on with the general registers of the one in place 0.
rv_vm ¦ last-registers-other-place ¦ give_registers(saved, regs, slot); ¦ give_registers(saved, regs, 0);
# One of its registers is another's.
rv_vm ¦ last-register-mixed-up ¦     regs.r14 = saved.r14[slot as usize]; ¦     regs.r14 = saved.r15[slot as usize];
# They are kept as those of place 0.
rv_vm ¦ last-registers-kept-elsewhere ¦ keep_registers(saved, regs, slot); ¦ keep_registers(saved, regs, 0);
# They are not kept at all, but for a processor that starts anew.
rv_vm ¦ last-registers-not-kept ¦     saved.rax[slot as usize] = regs.rax; ¦     if saved.afresh[slot as usize] == 0 {⏎        return;⏎    }⏎    saved.rax[slot as usize] = regs.rax;
# The first entry after another ran is with RAX 0.
rv_vm ¦ last-first-entry-rax ¦             loaded = chosen;⏎            launched = 0; ¦             loaded = chosen;⏎            regs.rax = 0;⏎            launched = 0;

# The answer to a connection that a machine opened goes to machine 0, over IPv4.
rv_net ¦ last-answer-to-0 ¦ let what = fours[n as usize].what;⏎    let vm = what / 0x400 % 64; ¦ let what = fours[n as usize].what;⏎    let vm = 0;
# Over IPv6.
rv_net ¦ last-answer-six-to-0 ¦ let what = sixes[n as usize].what;⏎    let vm = what / 0x400 % 64; ¦ let what = sixes[n as usize].what;⏎    let vm = 0;
# The machine is read from the wrong bits of the connection.
rv_net ¦ last-answer-from-words ¦ let what = fours[n as usize].what;⏎    let vm = what / 0x400 % 64; ¦ let what = fours[n as usize].what;⏎    let vm = what / 0x800 % 64;
# A connection is written down as the next machine's.
rv_net ¦ last-connection-of-next ¦ let base = 1 + protocol * 2 + vm % 64 * 0x400 ¦ let base = 1 + protocol * 2 + (vm + 1) % 64 * 0x400
# It is written down in the place of another one.
rv_net ¦ last-connection-other-place ¦     talks[oldest as usize] = TalkSix { what, there: ip, host }; ¦     talks[0] = TalkSix { what, there: ip, host };
# A field of a virtual processor's VMCS is kept as that of place 0.
rv_vm ¦ last-fields-kept-elsewhere ¦ saved.fields[(slot * 51 + i) as usize] = value; ¦ saved.fields[i as usize] = value;
# It is given from there.
rv_vm ¦ last-fields-other-place ¦ let value = saved.fields[(slot * 51 + i) as usize]; ¦ let value = saved.fields[i as usize];
# The last field is not kept.
rv_vm ¦ last-field-not-kept ¦     while i < 51 {⏎        let mut value ¦     while i < 50 {⏎        let mut value
# It is not given.
rv_vm ¦ last-field-not-given ¦     while i < 51 {⏎        let field ¦     while i < 50 {⏎        let field
# Each field is given the next one's value.
rv_vm ¦ last-fields-shifted ¦ let value = saved.fields[(slot * 51 + i) as usize]; ¦ let value = saved.fields[(slot * 51 + (i + 1) % 51) as usize];
# A virtual processor in long mode goes on out of it.
rv_vm ¦ last-long-mode-lost ¦ if saved.entry[slot as usize] != 0 { 0xd3ff } else { 0xd1ff } ¦ 0xd1ff
# One that starts anew changes the fields of the next place.
rv_vm ¦ last-first-fields-next ¦ saved.fields[(slot * 51 + i) as usize] = first_value ¦ saved.fields[((slot + 1) % 16 * 51 + i) as usize] = first_value

# An interrupt that is posted for a virtual processor replaces those that wait.
rv_vm ¦ last-interrupt-lost ¦ set_own(local, slot, OWN_WAITING + i, waiting | came); ¦ set_own(local, slot, OWN_WAITING + i, came);
# It waits for the next virtual processor.
rv_vm ¦ last-interrupt-next-place ¦ set_own(local, slot, OWN_WAITING + i, waiting | came); ¦ set_own(local, (slot + 1) % 16, OWN_WAITING + i, waiting | came);
# An interrupt is delivered that nobody sent.
rv_vm ¦ last-interrupt-made-up ¦ 0x8000_0000 + vector) ¦ 0x8000_0000 + vector / 2 + 16)
# Taking one interrupt from those that wait takes the others of its word with it.
rv_vm ¦ last-interrupts-cleared ¦ word & !one ¦ 0
# The timer's time comes, and nothing happens.
rv_vm ¦ last-timer-silent ¦ mark(local, slot, OWN_WAITING, entry % 256, true); ¦ let _ = entry;
# The timer goes off before its time.
rv_vm ¦ last-timer-early ¦ if deadline != 0 && now >= deadline { ¦ if deadline != 0 {
# The time that a virtual processor sets is another one's.
rv_vm ¦ last-timer-other-place ¦ set_own(local, slot, OWN_DEADLINE, value); ¦ set_own(local, 0, OWN_DEADLINE, value);
# The most urgent interrupt is said to be one that does not wait.
rv_vm ¦ last-highest-wrong ¦ return i * 64 + b; ¦ return i * 64 + b / 2 + 1;
# An exit is handled for the machine after the one that is held.
rv_vm ¦ last-exit-other-machine ¦ order.wrapping_sub(1) % 64, order / 0x100 % 64, count_in(order), slot, reason ¦ order % 64, order / 0x100 % 64, count_in(order), slot, reason

# ---- rv_net

# A no-op control, so it survives: a doc comment of rv_net changes, which shows that its trial can
# pass.
~rv_net ¦ x-baseline-net ¦ /// Handles a frame of `len` bytes from a machine, ¦ /// Handles one frame of `len` bytes from a machine,
# A read may go past the end of the shared buffer, by a length in a frame.
rv_net ¦ net-read-past-buffer ¦ if at < LIMIT { hw_buffer_get(hw, at) } else { 0 } ¦ hw_buffer_get(hw, at)
# A write may.
rv_net ¦ net-write-past-buffer ¦     if at < LIMIT {⏎        hw_buffer_put(hw, at, value % 256);⏎    }⏎ ¦     hw_buffer_put(hw, at, value % 256);⏎
# The length that the firmware's side says is not checked.
rv_net ¦ net-length-unchecked ¦ received >= 14 && received <= 1514 ¦ received >= 14
# A way's port outside comes with the rest of its word.
rv_net ¦ net-way-port-unbounded ¦             return found % 0x1_0000;⏎ ¦             return found;⏎
# Any port outside leads to a machine, once one does.
rv_net ¦ net-any-way-in ¦ if found != 0 && found % 0x1_0000 == port {⏎            return found; ¦ if found != 0 {⏎            return found;
# A packet that is not of IPv4 is taken for one.
rv_net ¦ net-any-version ¦ if first / 16 != 4 || header ¦ if header
# An IPv6 connection's place may be past the last.
rv_net ¦ six-place-unbounded ¦         let n = (start + i) % COUNT;⏎        let t = talks[n as usize];⏎        if t.what == what && t.there.high ¦         let n = start + i;⏎        let t = talks[n as usize];⏎        if t.what == what && t.there.high
# The words of an IPv6 connection, past the end of all.
rv_net ¦ six-connection-moved ¦ there: ip, host };⏎    hw_word_put(hw, SIX_CONNECTIONS + oldest, time ¦ there: ip, host };⏎    hw_word_put(hw, SIX_CONNECTIONS + oldest * 12, time
# The same, by a port that is not counted from the first.
rv_net ¦ six-port-unchecked ¦     let n = port - PORTS;⏎    let what = talks[n as usize].what;⏎    let there = six_in ¦     let n = port;⏎    let what = talks[n as usize].what;⏎    let there = six_in
# The place for a new neighbour may be past the table's end.
rv_net ¦ six-neighbour-unbounded ¦         let turn = link.turn % 16; ¦         let turn = link.turn;
# A way in by IPv6 answers all the internet, not only the network outside.
rv_net ¦ six-way-from-anywhere ¦ if near_six(link, from) && host != 0 { ¦ if host != 0 {
# Over IPv6, a machine sends as another.
rv_net ¦ six-any-sender ¦ if from.high != net || outside.high == 0 ¦ if outside.high == 0

# ---- rv_net: what is changed in a packet (`turn`, `turn_six`, `sealed`)

# The checksum stays as it was when the port changes.
rv_net ¦ pkt-sum-forgotten ¦     let sum = amended(two(h, sum_at), two(h, at), value);⏎    set_two(h, at, value);⏎    set_two(h, sum_at, sum); ¦     set_two(h, at, value);
# It is corrected the wrong way round.
rv_net ¦ pkt-sum-backwards ¦ amended(two(h, sum_at), four(h, at), value); ¦ amended(two(h, sum_at), value, four(h, at));
# The carry of one's complement is lost.
rv_net ¦ pkt-carry-lost ¦     if twice >= 65536 { twice - 65535 } else { twice } ¦     once % 65536
# TCP's checksum is looked for in UDP's place.
rv_net ¦ pkt-sum-other-place ¦ if protocol == TCP { l4 + 16 } else if protocol == UDP ¦ if protocol == UDP || protocol == TCP
# The receiver's port is changed instead of the sender's.
rv_net ¦ pkt-other-port ¦ if sender { l4 } else { l4 + 2 }⏎    } else { ¦ if sender { l4 + 2 } else { l4 }⏎    } else {
# The sender's address is changed instead of the receiver's.
rv_net ¦ pkt-other-address ¦ if sender { 12 } else { 16 } ¦ if sender { 16 } else { 12 }
# A UDP packet without a checksum gets a wrong one.
rv_net ¦ pkt-udp-none ¦     if protocol == UDP && two(h, sum_at) == 0 {⏎        set_four( ¦     if protocol == UDP && port == 0 {⏎        set_four(
# A UDP checksum that comes to 0 says that there is none.
rv_net ¦ pkt-udp-zero ¦ to.low % 4294967296);⏎    turn_two(h, port_at, sum_at, port);⏎    if protocol == UDP && ¦ to.low % 4294967296);⏎    turn_two(h, port_at, sum_at, port);⏎    if protocol == TCP &&
# Two parts of an IPv6 address change places.
rv_net ¦ pkt-six-swapped ¦ to_at + 8, sum_at, to.low / 4294967296); ¦ to_at + 8, sum_at, to.low % 4294967296);
# The header's old checksum is counted in the new one.
rv_net ¦ pkt-seal-not-cleared ¦     set_two(h, 10, 0);⏎ ¦     set_two(h, 10, 1);⏎
# The last pair of a header is not summed.
rv_net ¦ pkt-seal-short ¦ while i < len / 2 {⏎        sum = fold(sum + two(h, i * 2)); ¦ while i + 1 < len / 2 {⏎        sum = fold(sum + two(h, i * 2));
# A byte that is not of the address is changed too.
rv_net ¦ pkt-byte-more ¦     set_four(h, at, value);⏎    set_two(h, sum_at, sum); ¦     set_four(h, at, value);⏎    set_two(h, sum_at, sum);⏎    h.bytes[8] = 64;
# A packet goes outside from ratvisor's address in the machine's network.
rv_net ¦ pkt-wrong-sender ¦ given_out(h, header, names, to, outside, port_there) ¦ given_out(h, header, names, to, own, port_there)
# What came for a forwarded port goes to machine 0.
rv_net ¦ way-in-delivers-to-0 ¦     deliver(hw, layout, turns, vm, FROM_OUTSIDE, len);⏎}⏎⏎/// The same over IPv6, where the machine ¦     deliver(hw, layout, turns, 0, FROM_OUTSIDE, len);⏎}⏎⏎/// The same over IPv6, where the machine
# The way in is looked up by the port that the packet comes from.
rv_net ¦ way-in-by-source ¦ way_in(ways, two(h, port_place(protocol, l4, false))) ¦ way_in(ways, two(h, port_place(protocol, l4, true)))
# An answer goes to machine 0.
rv_net ¦ way-back-delivers-to-0 ¦     deliver(hw, layout, turns, vm, FROM_OUTSIDE, if total ¦     deliver(hw, layout, turns, 0, FROM_OUTSIDE, if total

# What a machine sends to ratvisor is answered to machine 0.
rv_net ¦ copy-answer-to-0 ¦ send_arp(hw, layout, turns, ways, vm, &asked, &new); ¦ send_arp(hw, layout, turns, ways, 0, &asked, &new);
# A connection is written down as machine 0's.
rv_net ¦ way-out-registers-0 ¦ { open(hw, fours, vm, h ¦ { open(hw, fours, 0, h
# The same, where the key is made.
rv_net ¦ way-out-registers-0-throughout ¦ let what = what_of(protocol, vm, port, there, names);⏎    let times = times_at(hw, CONNECTIONS ¦ let what = what_of(protocol, 0, port, there, names);⏎    let times = times_at(hw, CONNECTIONS
# IPv6: a connection is written down as machine 0's, with a key that says so too.
rv_net ¦ six-out-registers-0-throughout ¦ { open_six(hw, sixes, vm, h ¦ { open_six(hw, sixes, 0, h

# ---- A reply is of the connection that its headers name
# A packet from any address outside is taken for an answer, if its ports fit.
rv_net ¦ talk-any-address ¦     if what != same || talks[n as usize].there != there { ¦     if what != same {
# One from any port or of another protocol, if its address fits.
rv_net ¦ talk-any-port ¦     if what != same || talks[n as usize].there != there { ¦     if talks[n as usize].there != there {
# IPv6: only half of the address has to fit.
rv_net ¦ talk-six-half-address ¦     if what != same || talks[n as usize].there.high != there.high || talks[n as usize].there.low != there.low { ¦     if what != same || talks[n as usize].there.high != there.high {
# The next connection is looked at.
rv_net ¦ talk-next-connection ¦ let what = talks[n as usize].what;⏎    let there = four(h ¦ let what = talks[((n + 1) % 4096) as usize].what;⏎    let there = four(h
# What an ICMP error quotes is read as an answer, with the two sides the wrong way round.
rv_net ¦ talk-quoted-as-answer ¦ answered(fours, &key, key_l4, error) ¦ answered(fours, &key, key_l4, false)
# The same over IPv6.
rv_net ¦ talk-six-quoted-as-answer ¦ answered_six(sixes, &key, error) ¦ answered_six(sixes, &key, false)
# A connection is written down with the machine's own port in the place of the one outside.
rv_net ¦ talk-opened-wrong-port ¦ let there = peer(h, protocol, l4, false);⏎    let what = what_of( ¦ let there = peer(h, protocol, l4, true);⏎    let what = what_of(
# The protocol is not part of what a connection is, so UDP answers TCP.
rv_net ¦ talk-any-protocol ¦ let base = 1 + protocol * 2 + vm ¦ let base = 1 + vm
# A connection to another address outside is taken for this one.
rv_net ¦ talk-found-other-address ¦ if t.what == what && t.there == ip { ¦ if t.what == what {
# IPv6: that of another address of the machine.
rv_net ¦ talk-six-found-other-host ¦  && t.there.low == ip.low && t.host == host { ¦  && t.there.low == ip.low {
# What is written down is ratvisor's own address, and not the one that the packet is for.
rv_net ¦ talk-to-own-address ¦ open(hw, fours, vm, h, header, names, to) ¦ open(hw, fours, vm, h, header, names, own)
# Another place is overwritten besides the new connection's.
rv_net ¦ talk-overwrites-another ¦     talks[oldest as usize] = Talk { what, there: ip }; ¦     talks[oldest as usize] = Talk { what, there: ip };⏎    talks[start as usize] = Talk { what, there: ip };

# ---- What a frame that is led on becomes, and what ratvisor answers itself
# An answer is given ratvisor's address in the machine's network, and not the machine's.
rv_net ¦ back-to-own-address ¦     turn(&mut new, protocol, l4, false, own, inner); ¦     turn(&mut new, protocol, l4, false, router, inner);
# It keeps the port outside.
rv_net ¦ back-port-stays ¦     turn(&mut new, protocol, l4, false, own, inner); ¦     turn(&mut new, protocol, l4, false, own, 40000 + n);
# It is written back as it came.
rv_net ¦ back-unchanged ¦ lead_back(hw, layout, turns, ways, fours, &key, &new, key_l4 ¦ lead_back(hw, layout, turns, ways, fours, &key, &key, key_l4
# What answers a name's question seems to come from the server outside.
rv_net ¦ back-names-from-outside ¦     if names {⏎        turn(&mut new, protocol, l4, true, router, 53);⏎    } ¦     if names && false {⏎        turn(&mut new, protocol, l4, true, router, 53);⏎    }
# In a quoted packet the receiver's port is changed, and not the sender's.
rv_net ¦ back-quoted-other-port ¦ set_two(&mut new, port_place(protocol, l4, true), inner); ¦ set_two(&mut new, port_place(protocol, l4, false), inner);
# IPv6: an answer is for ratvisor's address there.
rv_net ¦ back-six-to-ratvisor ¦     turn_six(&mut new, protocol, false, host, inner); ¦     turn_six(&mut new, protocol, false, Six { high: net, low: 1 }, inner);
# IPv6: a quoted packet keeps its sender.
rv_net ¦ back-six-quoted-sender ¦         set_six(&mut new, 8, host); ¦         set_six(&mut new, 24, host);
# Half of an IPv6 address is not written.
rv_net ¦ back-six-half ¦     set_four(h, at + 12, ip.low % 0x1_0000_0000); ¦
# What comes for a way in is for the port outside there too.
rv_net ¦ in-port-stays ¦ turn(&mut new, protocol, header, false, own_of(ways, vm), found / 0x1_0000 % 0x1_0000); ¦ turn(&mut new, protocol, header, false, own_of(ways, vm), found % 0x1_0000);
# It is for the next machine's address.
rv_net ¦ in-other-address ¦ turn(&mut new, protocol, header, false, own_of(ways, vm), ¦ turn(&mut new, protocol, header, false, own_of(ways, vm + 1),
# Over IPv6, the port stays.
rv_net ¦ in-six-port-stays ¦ turn_six(&mut new, protocol, false, own, found / 0x1_0000 % 0x1_0000); ¦ turn_six(&mut new, protocol, false, own, found % 0x1_0000);
# ratvisor answers that the one who asked has the address.
rv_net ¦ arp-says-other-address ¦ arp(2, who, mac, ip, who, four(asked, 28)) ¦ arp(2, who, mac, four(asked, 28), who, ip)
# The answer is a question again.
rv_net ¦ arp-answer-asks ¦ arp(2, who, mac, ip, ¦ arp(1, who, mac, ip,
# The frame is for the wrong card.
rv_net ¦ arp-to-itself ¦     set_card(&mut h, 0, to); ¦     set_card(&mut h, 0, mac);
# The last field of ARP is a byte too early.
rv_net ¦ arp-field-moved ¦     set_four(&mut h, 38, their_ip); ¦     set_four(&mut h, 37, their_ip);
# A ping is answered with its addresses as they were.
rv_net ¦ pong-not-turned ¦     set_four(&mut new, 12, four(h, 16));⏎    set_four(&mut new, 16, four(h, 12)); ¦     set_four(&mut new, 12, four(h, 12));⏎    set_four(&mut new, 16, four(h, 16));
# Its checksum stays, though the kind changed.
rv_net ¦ pong-checksum-stays ¦     turn_two(&mut new, l4, l4 + 2, two(h, l4) % 256); ¦     set_two(&mut new, l4, two(h, l4) % 256);
# The answer to a machine's DHCP message offers ratvisor's own address.
rv_net ¦ dhcp-own-address ¦     set_pair(&mut p, 29, own); ¦     set_pair(&mut p, 29, server);
# A machine that asked for an address is told the next machine's.
rv_net ¦ dhcp-other-machine ¦     let p = offer(&asked, own_of(ways, vm), card_of(hw, vm), ¦     let p = offer(&asked, own_of(ways, vm + 1), card_of(hw, vm),
# The answer is a question still.
rv_net ¦ dhcp-not-an-answer ¦     set_part(&mut p, 21, 0x200 + part(asked, 21) % 256); ¦     set_part(&mut p, 21, 0x100 + part(asked, 21) % 256);
# The answer has not all of the card's address of who asked.
rv_net ¦ dhcp-card-cut ¦     while i < 43 { ¦     while i < 37 {
# What an earlier message had for names stays in the answer.
rv_net ¦ dhcp-names-stay ¦     while i < 43 { ¦     while i < 60 {
# The router is no router's address.
rv_net ¦ dhcp-router ¦     set_pair(p, 153, if leads { own } else { 0 }); ¦     set_pair(p, 153, if leads { own + 1 } else { 0 });
# An option is a part too early, in the one before it.
rv_net ¦ dhcp-option-moved ¦     set_part(p, 158, 0x1a02); ¦     set_part(p, 157, 0x1a02);
# The options do not end.
rv_net ¦ dhcp-no-end ¦     set_part(p, 160, 0xff00); ¦
# ratvisor asks for the server's address, and not the one that it was offered.
rv_net ¦ dhcp-asks-server ¦         set_pair(&mut p, 147, offered); ¦         set_pair(&mut p, 147, server);
# ratvisor's own message does not name its card.
rv_net ¦ dhcp-no-card ¦     set_mac(&mut p, 35, mac); ¦
# The IPv4 header's checksum is not written.
rv_net ¦ envelope-not-sealed ¦     seal_page(p, 7, 10, 12, 0); ¦
# It is of one part too few.
rv_net ¦ envelope-sealed-short ¦     seal_page(p, 7, 10, 12, 0); ¦     seal_page(p, 7, 9, 12, 0);
# The checksum's own place does not count as 0.
rv_net ¦ page-old-sum ¦     set_part(p, at, 0);⏎    let sum = fold(total ¦     set_part(p, at, 1);⏎    let sum = fold(total
# The sum leaves out the last part.
rv_net ¦ page-sum-short ¦     while i < n {⏎        sum = fold(sum + part(p, from + i)); ¦     while i + 1 < n {⏎        sum = fold(sum + part(p, from + i));
# A card's address is written with its halves the other way round.
rv_net ¦ page-pair-turned ¦     set_part(p, n, value / 65536);⏎    set_part(p, n + 1, value % 65536); ¦     set_part(p, n, value % 65536);⏎    set_part(p, n + 1, value / 65536);
# An ICMPv6 checksum does not count the message's length.
rv_net ¦ neighbour-sum-no-length ¦     seal_page(&mut p, 11, 32, 28, 32 + ICMP6); ¦     seal_page(&mut p, 11, 32, 28, ICMP6);
# It does not count the sender's address.
rv_net ¦ router-sum-no-source ¦     seal_page(&mut p, 11, 60, 28, 88 + ICMP6); ¦     seal_page(&mut p, 19, 52, 28, 88 + ICMP6);
# It is in the place of the message's kind.
rv_net ¦ seeks-sum-moved ¦     seal_page(&mut p, 11, 24, 28, 16 + ICMP6); ¦     seal_page(&mut p, 11, 24, 27, 16 + ICMP6);
# A message says that a router led it on, so nobody takes it.
rv_net ¦ six-hops ¦     set_part(&mut p, 10, ICMP6 * 256 + 255); ¦     set_part(&mut p, 10, ICMP6 * 256 + 64);
# Sender and receiver are swapped.
rv_net ¦ six-ends-swapped ¦     set_ip_six(&mut p, 11, source);⏎    set_ip_six(&mut p, 19, target); ¦     set_ip_six(&mut p, 11, target);⏎    set_ip_six(&mut p, 19, source);
# ratvisor says that it leads outside when it does not.
rv_net ¦ router-always-leads ¦     set_part(&mut p, 30, if leads { 1800 } else { 0 }); ¦     set_part(&mut p, 30, 1800);
# The name server is the network's address with a 0 at the end.
rv_net ¦ router-names-address ¦     set_ip_six(&mut p, 63, Six { high: net, low: 1 }); ¦     set_ip_six(&mut p, 63, Six { high: net, low: 0 });
# The bit that has a machine make its own address is not set.
rv_net ¦ router-no-own-addresses ¦     set_pair(&mut p, 43, 0x304_40c0); ¦     set_pair(&mut p, 43, 0x304_4080);
# An answer to a neighbour is about no address.
rv_net ¦ neighbour-no-address ¦     set_ip_six(&mut p, 31, ip); ¦
# A packet goes outside from the port that the machine used.
rv_net ¦ out-port-stays ¦     turn(&mut new, protocol, l4, true, outside, port); ¦     turn(&mut new, protocol, l4, true, outside, two(h, port_place(protocol, l4, true)));
# A question for a name goes to ratvisor's own address, outside.
rv_net ¦ out-names-stay ¦     if names {⏎        turn(&mut new, protocol, l4, false, to, two(h, port_place(protocol, l4, false)));⏎    }⏎ ¦
# A packet keeps its hops, so it may go around for ever.
rv_net ¦ out-hops-stay ¦     new.bytes[8] = new.bytes[8] - 1;⏎ ¦
# The IPv4 header is sealed before the hops are counted.
rv_net ¦ out-sealed-early ¦     new.bytes[8] = new.bytes[8] - 1;⏎    sealed(&mut new, l4); ¦     sealed(&mut new, l4);⏎    new.bytes[8] = new.bytes[8] - 1;
# A machine sends with any address.
rv_net ¦ out-any-sender ¦     if four(h, 12) != own_of(ways, vm) {⏎        return nothing(true);⏎    }⏎ ¦
# With one hop left the packet goes on.
rv_net ¦ out-no-hops ¦     if h.bytes[8] < 2 { ¦     if h.bytes[8] < 1 {
# The port outside is the next connection's.
rv_net ¦ out-next-port ¦ if way { way_port } else { PORTS + n };⏎    let outside ¦ if way { way_port } else { PORTS + n + 1 };⏎    let outside
# A port to which there is a way in is taken for that of another machine.
rv_net ¦ way-out-any-machine ¦         if found != 0 && found / 0x1_0000_0000 % 64 == vm % 64 && found / 0x1_0000 % 0x1_0000 == port { ¦         if found != 0 && found / 0x1_0000 % 0x1_0000 == port {
# Over IPv6, a packet goes outside with the machine's own address.
rv_net ¦ out-six-own-address ¦     turn_six(&mut new, protocol, true, outside, port); ¦     turn_six(&mut new, protocol, true, six_in(h, 8), port);
# Over IPv6, a packet keeps its hops.
rv_net ¦ out-six-hops-stay ¦     new.bytes[7] = new.bytes[7] - 1;⏎ ¦
# Over IPv6, the connection is written down with ratvisor's part of the address.
rv_net ¦ out-six-host ¦ open_six(hw, sixes, vm, h, names, to, from.low) ¦ open_six(hw, sixes, vm, h, names, to, 1)
# An ICMP error is led back for ratvisor's address.
rv_net ¦ error-address-stays ¦ error_back(&h, header, own_of(ways, vm), &key, &new) ¦ error_back(&h, header, inside(ways, vm), &key, &new)
# Its checksum does not see that the quoted packet changed.
rv_net ¦ error-sum-stays ¦ amended(two(h, l4 + 2), sum_of(old, 80), sum_of(new, 80)) ¦ amended(two(h, l4 + 2), sum_of(old, 80), sum_of(old, 80))
# It sees only what changed in the quoted IP header.
rv_net ¦ error-sum-short ¦ amended(two(h, l4 + 2), sum_of(old, 80), sum_of(new, 80)) ¦ amended(two(h, l4 + 2), sum_of(old, 20), sum_of(new, 20))
# The error's own IPv4 header is not sealed.
rv_net ¦ error-not-sealed ¦     sealed(&mut outer, l4);⏎ ¦
# Over IPv6, the error's checksum does not count half of the new address.
rv_net ¦ error-six-half ¦     turn_four(&mut outer, 36, 42, host.low % 0x1_0000_0000); ¦     set_four(&mut outer, 36, host.low % 0x1_0000_0000);
# Over IPv6, it is what it was before the quoted packet changed.
rv_net ¦ error-six-turned ¦ amended(two(&outer, 42), sum_of(old, 80), sum_of(new, 80)) ¦ amended(two(&outer, 42), sum_of(new, 80), sum_of(old, 80))
# A ping over IPv6 is answered with a question.
rv_net ¦ pong-six-asks ¦     turn_two(&mut new, 40, 42, 0x8100 + two(h, 40) % 256); ¦     turn_two(&mut new, 40, 42, 0x8000 + two(h, 40) % 256);
# And for ratvisor itself.
rv_net ¦ pong-six-not-turned ¦     set_six(&mut new, 24, from); ¦     set_six(&mut new, 24, to);
# What comes for a way in has the old header's checksum.
rv_net ¦ in-not-sealed ¦                 sealed(&mut new, header);⏎ ¦
# A piece of a packet, which has no ports, is taken for a whole one.
rv_net ¦ whole-any-piece ¦  || two(h, 6) % 0x4000 != 0 { ¦  {
# A packet that says it is longer than its frame goes on, with what was in the buffer before.
rv_net ¦ whole-any-length ¦ total < header + 8 || total + 14 > len || ¦ total < header + 8 ||
# The same over IPv6.
rv_net ¦ whole-six-any-length ¦ rest < 8 || rest + 54 > len || ¦ rest < 8 ||
# Over IPv6, further headers are taken for ports.
rv_net ¦ whole-six-any-kind ¦  || protocol != TCP && protocol != UDP && protocol != ICMP6 {⏎        return 0; ¦  {⏎        return 0;
# The last byte of a packet's headers is not written back.
rv_net ¦ store-short ¦     while i < 80 {⏎        put8(hw, ip + i, h.bytes[i as usize] as u64); ¦     while i < 79 {⏎        put8(hw, ip + i, h.bytes[i as usize] as u64);
# A message that ratvisor writes is a byte off in the buffer.
rv_net ¦ store-page-moved ¦         put16(hw, e + i * 2, p.parts[i as usize] as u64); ¦         put16(hw, e + i * 2 + 1, p.parts[i as usize] as u64);
# Two bytes are written the wrong way round.
rv_net ¦ put-turned ¦     put8(hw, at, value / 256);⏎    put8(hw, at + 1, value); ¦     put8(hw, at, value);⏎    put8(hw, at + 1, value / 256);
# A machine gets the frame with the headers that it had outside.
rv_net ¦ back-stores-old ¦     } else {⏎        store(hw, ip, new);⏎    }⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, if total ¦     } else {⏎        store(hw, ip, h);⏎    }⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, if total
# The headers of an error are written over the quoted ones.
rv_net ¦ back-stores-outer-last ¦         store(hw, ip, outer);⏎        store(hw, ip + header + 8, new); ¦         store(hw, ip + header + 8, new);⏎        store(hw, ip, outer);
# The quoted headers are written in the place of the error's own message.
rv_net ¦ back-stores-quote-early ¦ store(hw, ip + header + 8, new); ¦ store(hw, ip + header, new);
# What comes for a way in keeps the headers that it had outside.
rv_net ¦ in-stores-old ¦     store(hw, FROM_OUTSIDE + FRAME + 14, new);⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, len);⏎}⏎⏎/// The same ¦     store(hw, FROM_OUTSIDE + FRAME + 14, h);⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, len);⏎}⏎⏎/// The same
# What a machine sends goes outside with the headers that the machine wrote.
rv_net ¦ out-stores-old ¦     store(hw, e + 14, new);⏎    let own_mac = turned(hw_net_mac(hw));⏎    put48(hw, e, hop_mac);⏎    put48(hw, e + 6, own_mac);⏎    if total ¦     store(hw, e + 14, h);⏎    let own_mac = turned(hw_net_mac(hw));⏎    put48(hw, e, hop_mac);⏎    put48(hw, e + 6, own_mac);⏎    if total
# The zeros that fill a short frame begin in the packet.
rv_net ¦ out-fills-early ¦         zeros(hw, e + 14 + total, 46 - total); ¦         zeros(hw, e + total, 60 - total);
# The cards' addresses are written over the packet.
rv_net ¦ deliver-card-moved ¦     put48(hw, from + FRAME + 6, OWN_CARD); ¦     put48(hw, from + FRAME + 12, OWN_CARD);
# A DHCP message is heard that answers no question of ratvisor's.
rv_net ¦ lease-any-question ¦ at_one(m, 0) != 2 || at_four(m, 4) != lease.transaction ¦ at_one(m, 0) != 2
# A message is heard that is a question, not an answer.
rv_net ¦ lease-no-answer ¦ at_one(m, 0) != 2 || at_four(m, 4) ¦ at_four(m, 4)
# An address is taken from a server whose offer was not.
rv_net ¦ lease-any-server ¦ (lease.state == 2 && server == lease.server || lease.state == 3) ¦ (lease.state == 2 || lease.state == 3)
# An address is taken that was not the one offered.
rv_net ¦ lease-other-address ¦ kind == 5 && yours == lease.offered && yours != 0 ¦ kind == 5 && yours != 0
# An option that is too short is read all the same.
rv_net ¦ lease-short-option ¦ at + 2 + size <= len && at_one(m, at + 1) >= size ¦ at + 2 + size <= len
# An option is read past the end of the message.
rv_net ¦ lease-past-end ¦ at + 2 + size <= len && at_one ¦ at + 2 <= len && at_one
# The router is taken for the name server.
rv_net ¦ lease-names-router ¦ option_four(m, 6, router) ¦ option_four(m, 3, router)
# The lease is renewed only when it is over.
rv_net ¦ lease-renewed-late ¦ lease.next = time + long / 2; ¦ lease.next = time + long;
# Without an answer, ratvisor takes the address that was offered once.
rv_net ¦ lease-without-answer ¦         lease.address = 0;⏎ ¦         lease.address = lease.offered;⏎
# A card's address that is for many is taken for a neighbour's.
rv_net ¦ card-for-many ¦ !near(lease, ip) || mac / 0x100_0000_0000 % 2 == 1 { ¦ !near(lease, ip) {
# A neighbour that spoke to another is noted as a new one.
rv_net ¦ card-not-to-us ¦     } else if to_us {⏎        let turn = lease.turn % 16; ¦     } else {⏎        let turn = lease.turn % 16;
# A packet for the network outside goes to the router's card.
rv_net ¦ hop-always-router ¦ let hop = if near(lease, to) { to } else { lease.router }; ¦ let hop = lease.router;
# It goes to the card of the first neighbour, whoever that is.
rv_net ¦ hop-first-card ¦ let hop_mac = lease.cards[i as usize] ¦ let hop_mac = lease.cards[0]
# The frame has another card than the next hop's.
rv_net ¦ out-other-card ¦     put48(hw, e, hop_mac);⏎    put48(hw, e + 6, own_mac);⏎    if total ¦     put48(hw, e, own_mac);⏎    put48(hw, e + 6, own_mac);⏎    if total
# The same three by IPv6.
rv_net ¦ six-hop-always-router ¦ let hop = if close_by { to } else { link.router }; ¦ let hop = link.router;
# By IPv6 it goes to the first neighbour's card.
rv_net ¦ six-hop-first-card ¦ let hop_mac = link.cards[i as usize] ¦ let hop_mac = link.cards[0]
# By IPv6 the frame has another card than the next hop's.
rv_net ¦ six-out-other-card ¦     put48(hw, e, hop_mac);⏎    put48(hw, e + 6, own_mac);⏎    Frame ¦     put48(hw, e, own_mac);⏎    put48(hw, e + 6, own_mac);⏎    Frame
# A machine's address is noted as machine 0's.
rv_net ¦ six-place-of-another ¦     link.places[(vm % 64) as usize] = from.low; ¦     link.places[0] = from.low;
# A way in leads to the address of machine 0 in the network of its own machine.
rv_net ¦ six-way-other-place ¦ let host = link.places[vm as usize]; ¦ let host = link.places[0];
# A network that is for one link only is taken for the address outside.
rv_net ¦ six-takes-link-local ¦ net != 0 && net / 0x40_0000_0000_0000 != 0x3fa && ¦ net != 0 &&
# A network that hosts may not make addresses in is taken.
rv_net ¦ six-takes-not-autonomous ¦ at_one(m, at + 2) == 64 && at_one(m, at + 3) / 64 % 2 == 1 { ¦ at_one(m, at + 2) == 64 {
# The router stays one though it says that it is none.
rv_net ¦ six-router-stays ¦         link.router_until = 0; ¦         link.router_until = now;
# The name server is taken from the wrong place of the option.
rv_net ¦ six-names-place ¦ link.names = at_six(m, at + 8); ¦ link.names = at_six(m, at);
# ratvisor's own address outside is never known: the shell shows none, and a gateway may have the network outside (ratvisor#2).
rv_net ¦ outside-address-none ¦     ensures is { result ≡ lease.now.address % 4294967296 }⏎{⏎    address(lease)⏎} ¦     ensures is { result ≡ lease.now.address % 4294967296 }⏎{⏎    0⏎}
# The IPv6 address outside is never shown.
rv_net ¦ outside-six-none ¦     served(&lease.six, now)⏎ ¦     Six { high: 0, low: 0 }⏎
# The IPv6 address outside is kept when no router serves it any more.
rv_net ¦ outside-six-router-over ¦     if link.until <= now || link.router_until <= now { ¦     if link.until <= now {
# The IPv6 address outside is kept when its own time is over.
rv_net ¦ outside-six-time-over ¦     if link.until <= now || link.router_until <= now { ¦     if link.router_until <= now {
# Outside the proofs: the shell asks for the IPv6 address as at the start, so its time is never over (the contracts have no clock).
~rv_shell ¦ outside-six-no-clock ¦ outside_six(lease, seconds(hw)) ¦ outside_six(lease, 0)
# An option is stepped over by too little.
rv_net ¦ six-option-step ¦         at += size * 8; ¦         at += size;
# The headers are written after the machine has got the frame; over IPv6; and for what answers a connection.
rv_net ¦ hand-in-late ¦     store(hw, FROM_OUTSIDE + FRAME + 14, new);⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, len);⏎}⏎⏎/// The same over IPv6, ¦     deliver(hw, layout, turns, vm, FROM_OUTSIDE, len);⏎    store(hw, FROM_OUTSIDE + FRAME + 14, new);⏎}⏎⏎/// The same over IPv6,
# The same again, as said above the one before: back late.
rv_net ¦ hand-back-late ¦         store(hw, ip, new);⏎    }⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, rest + 54); ¦     }⏎    deliver(hw, layout, turns, vm, FROM_OUTSIDE, rest + 54);⏎    if !quoted {⏎        store(hw, ip, new);⏎    }
# The same for a page of ratvisor's own, for its answer to who has its address, and for its answer to a ping.
rv_net ¦ hand-page-elsewhere ¦     store_page(hw, FROM_INSIDE + FRAME, p, len);⏎    net_give(hw, layout, turns, vm, FROM_INSIDE, len); ¦     store_page(hw, FROM_OUTSIDE + FRAME, p, len);⏎    net_give(hw, layout, turns, vm, FROM_INSIDE, len);
# The same again, as said above the one before: arp late.
rv_net ¦ hand-arp-elsewhere ¦     store(hw, FROM_INSIDE + FRAME, new);⏎    net_give(hw, layout, turns, vm, FROM_INSIDE, 42); ¦     store(hw, FROM_OUTSIDE + FRAME, new);⏎    net_give(hw, layout, turns, vm, FROM_INSIDE, 42);
# A frame is handled as machine 0's, whoever sent it.
rv_net ¦ hand-origin ¦ let frame = from_machine(hw, layout, turns, lease, ways, fours, sixes, vm, kind_in(&f), &head_of(&f), len); ¦ let frame = from_machine(hw, layout, turns, lease, ways, fours, sixes, 0, kind_in(&f), &head_of(&f), len);
# What comes by a way in goes to machine 0 as it came; and what answers a connection over IPv6.
rv_net ¦ hand-forward-caller ¦ lead_in(hw, layout, turns, ways, &h, &new, protocol, header, vm, if total + 14 < len { total + 14 } else { len }); ¦ deliver(hw, layout, turns, 0, FROM_OUTSIDE, len);
# The same again, as said above the one before: reply caller.
rv_net ¦ hand-reply-caller ¦     lead_back_six(hw, layout, turns, sixes, &key, &new, error, n, vm, net, &h, &outer, rest); ¦     deliver(hw, layout, turns, 0, FROM_OUTSIDE, rest + 54);
# What comes from outside goes to machine 0 before anything is looked at.
rv_net ¦ hand-outside-to-0 ¦         let frame = from_outside(hw, layout, turns, lease, ways, fours, sixes, received); ¦         deliver(hw, layout, turns, 0, FROM_OUTSIDE, received);⏎        let frame = from_outside(hw, layout, turns, lease, ways, fours, sixes, received);
# A machine is offered another's address, with another's card.
rv_net ¦ hand-offer-other ¦ let p = offer(&asked, own_of(ways, vm), card_of(hw, vm), ¦ let p = offer(&asked, own_of(ways, vm + 1), card_of(hw, vm + 1),

# ---- rv_term

# A no-op control, so it survives: a doc comment of rv_term changes, which shows that its trial
# can pass.
~rv_term ¦ x-baseline-term ¦ /// Writes one character at the cursor. ¦ /// Writes a character at the cursor.
# The cursor is put past the last column.
rv_term ¦ term-go-past-column ¦ term.x = if x < term.columns { x } ¦ term.x = if x < 10000 { x }
# Or the last row.
rv_term ¦ term-go-past-row ¦ term.y = if y < term.rows { y } ¦ term.y = if y <= term.rows { y }
# The part that scrolls ends past the last row.
rv_term ¦ term-region-past-end ¦         if bottom > term.rows {⏎            bottom = term.rows;⏎        }⏎ ¦
# The part that scrolls may start after its end.
rv_term ¦ term-region-empty ¦ if by < bottom { ¦ if true {
# A character goes past the last column without a new row.
rv_term ¦ term-no-wrap ¦ if term.x >= term.columns {⏎        term.x = 0; ¦ if false {⏎        term.x = 0;
# A control sequence has more arguments than there is room for.
rv_term ¦ term-too-many-arguments ¦             if term.count < 8 {⏎                term.count += 1;⏎            }⏎ ¦             term.count += 1;⏎
# A plane's row is not checked.
rv_term ¦ term-row-unchecked ¦ if row < 120 && column < 240 {⏎        hw_text_put ¦ if column < 240 {⏎        hw_text_put
# Outside the proofs (devices), so it survives: the cursor's new row is never scrolled to.
~rv_term ¦ x-term-never-scrolls ¦ scroll_up(hw, term, term.top, 1); ¦ let _ = 1;

# ---- The shell's commands do what they say (`Does`, `Shows`, `Creates`)

# `vm start` does nothing, and says nothing.
rv_shell ¦ does-start-nothing ¦         shell.told = start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target, forgotten); ¦         let _ = target;
# `vm stop` says that the machine is stopped, and it is not marked so.
rv_shell ¦ does-stop-unmarked ¦ mark(vms, slot, STOPPED);⏎        put_text(hw, b"stopped\r\n"); ¦ put_text(hw, b"stopped\r\n");
# `vm start` works on the second number of the line.
rv_shell ¦ does-start-other-number ¦ start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target, forgotten); ¦ start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, second, forgotten);
# `delete` says that it is done when there was no such machine.
rv_shell ¦ does-delete-lies ¦ if remove(vms, number as usize) { DONE } else { NOT_SO } ¦ if remove(vms, number as usize) { NOT_SO } else { DONE }
# `vm console` shows the machine after the one that was asked for.
rv_shell ¦ does-console-next ¦             shell.attached = target; ¦             shell.attached = target + 1;
# `vm create` takes the number of processors for the size.
rv_shell ¦ does-create-swapped ¦ second + second % 2, third, lo, hi); ¦ third, second, lo, hi);
# `vm create` refuses a size that a machine can have.
rv_shell ¦ does-create-refuses ¦         if second < 256 || second > 3072 && second % 1024 != 0 || second > 524288 {⏎            put_text(hw, b"not created: a virtual machine has 256 to 3072 MiB, or whole GiB (4096, 5120, ...)\r\n");⏎            shell.told ¦         if second < 512 || second > 3072 && second % 1024 != 0 || second > 524288 {⏎            put_text(hw, b"not created: a virtual machine has 256 to 3072 MiB, or whole GiB (4096, 5120, ...)\r\n");⏎            shell.told
# A command is not known by its name any more.
rv_shell ¦ does-word-unknown ¦         if bytes[start + i] != text[i] {⏎            return false; ¦         if bytes[start + i] != text[i] || i == 3 {⏎            return false;

# ---- rv_shell and ratvisor: running machines

# A machine that is not there is marked as running.
rv_shell ¦ shell-start-absent ¦     if vms.state[slot] != STOPPED {⏎        tell_not_stopped(hw); ¦     if false {⏎        tell_not_stopped(hw);
# A console number past the last machine is taken.
rv_shell ¦ shell-console-past-last ¦ if target < 64 && shell.vms.state[target as usize] != ABSENT { ¦ if target <= 64 && shell.vms.state[target as usize] != ABSENT {
# `system boot` marks machines that are not there as stopped.
rv_shell ¦ shell-stop-all-absent ¦ if vms.state[i] == RUNNING {⏎            if !rv_vm::stop ¦ if vms.state[i] != RUNNING {⏎            if !rv_vm::stop
# The disk is booted though machines run, and have their memory.
rv_shell ¦ shell-boot-while-running ¦ if !stop_all(hw, layout, &mut shell.vms) { ¦ if false {
# A processor that was taken from the firmware goes back to it, outside VMX.
ratvisor ¦ main-taken-returns ¦ const TAKEN: u64 = 0x1ff; ¦ const TAKEN: u64 = 0xff;
# A processor goes back to the firmware's guest though its VMCS was not made ready for it.
ratvisor ¦ main-back-not-ready ¦ if !become_firmware(hw, &mut config, &open, &parked) || ¦ let _ = become_firmware(hw, &mut config, &open, &parked);⏎        if
# The bootstrap processor's guest goes on after `boot` though its VMCS was not made ready.
ratvisor ¦ main-on-not-ready ¦ || !become_firmware(hw, &mut config, &open, &on) ¦ || (!become_firmware(hw, &mut config, &open, &on) && false)
# It goes on with the EPT of before, but is entered as if with that which has the pool.
ratvisor ¦ main-on-other-layout ¦ let stop = run(hw, regs, &config, &open, &on, bsp, &mut None); ¦ let stop = run(hw, regs, &config, layout, &on, bsp, &mut None);
# Or with an XCR0 that it may not take.
ratvisor ¦ main-back-xcr0-unchecked ¦ &parked) || !xcr0_fits(xcr0, config.xcr0_may) { ¦ &parked) {
# A processor that could not go back to the firmware's guest leaves by the way of those that never
# ran one.
ratvisor ¦ main-back-refusal-low ¦ &open, &parked, bsp, &mut None);⏎        return if stop < 0x100 { LAUNCH_REFUSED_LATE } else { stop }; ¦ &open, &parked, bsp, &mut None);⏎        return stop;
# Nor does the bootstrap processor, when it could not go on after `boot`.
ratvisor ¦ main-on-refusal-low ¦ &open, &on, bsp, &mut None);⏎        return if stop < 0x100 { LAUNCH_REFUSED_LATE } else { stop }; ¦ &open, &on, bsp, &mut None);⏎        return stop;

# ---- The volumes' area on a drive (rv_area), and what gives it to the machines ----

# A no-op control: a doc comment of rv_area.
~rv_area ¦ area-control ¦ /// Reads sectors of the area. ¦ /// Reads sectors of that area.
# What was read is taken from the buffer though the drive did not say that it is there.
rv_area ¦ area-read-unasked ¦     if !ask(hw, slots, READ, at, to.len() as u64 * 8) {⏎        area_lost(medium, &mut slots.line);⏎        return false;⏎    } ¦     let _ = ask(hw, slots, READ, at, to.len() as u64 * 8);
# The sector after the one that was asked for is read.
rv_area ¦ area-read-next ¦ !ask(hw, slots, READ, at, to.len() ¦ !ask(hw, slots, READ, at + 1, to.len()
# The drive is asked to write where it is to read.
rv_area ¦ area-read-writes ¦ !ask(hw, slots, READ, at, to.len() ¦ !ask(hw, slots, WRITE, at, to.len()
# A sector less than is needed is read.
rv_area ¦ area-read-short ¦ to.len() as u64 * 8) { ¦ to.len() as u64 * 8 - 512) {
# A read of more than the slot's buffer holds.
rv_area ¦ area-read-long ¦     if to.len() > MOST_WORDS || line_has ¦     if line_has
# A read that failed counts as one that went well.
rv_area ¦ area-read-failure-hidden ¦         area_lost(medium, &mut slots.line);⏎        return false;⏎    }⏎    area_got( ¦         area_lost(medium, &mut slots.line);⏎        return true;⏎    }⏎    area_got(
# A drive's failure to read is not noted.
rv_area ¦ area-read-failure-kept ¦         area_lost(medium, &mut slots.line);⏎        return false;⏎    }⏎    area_got( ¦         return false;⏎    }⏎    area_got(
# What the drive said before the request counts for it.
rv_area ¦ area-read-old-answer ¦     area_begin(medium, &mut slots.line, READ, at, to.len() as u64);⏎    if !ask(hw, slots, READ ¦     if !ask(hw, slots, READ
# The request begins only when its commands are over, so none of them counts.
rv_area ¦ area-read-begins-late ¦     area_begin(medium, &mut slots.line, READ, at, to.len() as u64);⏎    if !ask(hw, slots, READ, at, to.len() as u64 * 8) {⏎        area_lost(medium, &mut slots.line);⏎        return false;⏎    } ¦     if !ask(hw, slots, READ, at, to.len() as u64 * 8) {⏎        area_lost(medium, &mut slots.line);⏎        return false;⏎    }⏎    area_begin(medium, &mut slots.line, READ, at, to.len() as u64);
# A request begins while the drive still has a command of the one before.
rv_area ¦ area-read-over-old-command ¦     if to.len() > MOST_WORDS || line_has(&slots.line, AREA_SLOT) != 0 { ¦     if to.len() > MOST_WORDS {
# A write that the drive refused counts as done.
rv_area ¦ area-write-unanswered ¦     if !ask(hw, slots, WRITE, order.at(), order.long() as u64 * 8) {⏎        area_lost(medium, &mut slots.line);⏎        return false;⏎    } ¦     let _ = ask(hw, slots, WRITE, order.at(), order.long() as u64 * 8);
# The words go to another sector than the one that was cleared for them.
rv_area ¦ area-write-elsewhere ¦ if !ask(hw, slots, WRITE, order.at(), order ¦ if !ask(hw, slots, WRITE, order.at() / 2, order
# Words go to the buffer while the drive may still read from it.
rv_area ¦ area-write-over-old-command ¦  || line_has(&slots.line, AREA_SLOT) != 0 {⏎        area_given_up( ¦  {⏎        area_given_up(
# Any write is let through as one to an area that is being made.
rv_area ¦ area-write-as-blank ¦         set(self.hw, self.slots, &mut self.medium, None, order)⏎ ¦         let leave = area_leave(self.hw, &mut self.medium);⏎        set(self.hw, self.slots, &mut self.medium, Some(&leave), order)⏎
# Only a write at sector 1024 is, which then never returns.
rv_area ¦ area-write-as-blank-hangs ¦         set(self.hw, self.slots, &mut self.medium, None, order)⏎ ¦         if order.at() == 1024 {⏎            let leave = area_leave(self.hw, &mut self.medium);⏎            let _ = set(self.hw, self.slots, &mut self.medium, Some(&leave), order);⏎            loop {}⏎        }⏎        set(self.hw, self.slots, &mut self.medium, None, order)⏎
# After a flush the area's history is as short as when ratvisor found it. Someone takes the leave again then.
rv_area ¦ area-leave-after-flush ¦     area_kept(medium, &mut slots.line);⏎ ¦     area_kept(medium, &mut slots.line);⏎    let _again = area_leave(hw, medium);⏎
# The leave is taken twice when the area is found.
rv_area ¦ area-leave-twice ¦     let leave = area_leave(hw, &mut medium);⏎ ¦     let _first = area_leave(hw, &mut medium);⏎    let leave = area_leave(hw, &mut medium);⏎
# A write to a volume is said to be one to the volume after it.
rv_area ¦ area-put-said-of-next ¦     area_means(&volumes.leave, &mut volumes.medium, PUT, vol, sector, ¦     area_means(&volumes.leave, &mut volumes.medium, PUT, vol + 1, sector,
# It is not said at all: what was asked last may be written.
rv_area ¦ area-put-not-said ¦     area_means(&volumes.leave, &mut volumes.medium, PUT, vol, sector, &volumes.work.words[from as usize..to as usize]);⏎ ¦     let _said = &volumes.work.words[from as usize..to as usize];⏎
# To delete a volume is said to be to make one.
rv_area ¦ area-delete-said-create ¦     }⏎    let chunks = volumes.chunks as usize;⏎    area_means(&volumes.leave, &mut volumes.medium, DELETE, vol, 0, &[]);⏎    let mut area = Area { hw, slots: &mut *slots, medium: replace(&mut volumes.medium, area_none()) }; ¦     }⏎    let chunks = volumes.chunks as usize;⏎    area_means(&volumes.leave, &mut volumes.medium, CREATE, vol, 0, &[]);⏎    let mut area = Area { hw, slots: &mut *slots, medium: replace(&mut volumes.medium, area_none()) };
# A clone is said to be made the other way round.
rv_area ¦ area-clone-said-swapped ¦     area_means(&volumes.leave, &mut volumes.medium, CLONE, from, to, ¦     area_means(&volumes.leave, &mut volumes.medium, CLONE, to, from,
# The volumes are asked to write one sector further on than was said, to the same volume.
rv_area ¦ area-put-other-sector ¦ [..chunks], vol, sector, &volumes.work.words ¦ [..chunks], vol, sector.wrapping_add(1), &volumes.work.words
# A write may leave any area that can be loaded: other volumes may be lost.
rv_area ¦ area-promise-any-volumes ¦ ghost promise = { λ frame. specs.Meant frame.request }; ¦ ghost promise = { λ _. specs.WellFormed };
# The words for sector 1024 are put as ordered, and the drive is asked to write them at the area's start; nothing goes on
# after that.
rv_area ¦ area-write-start-then-hangs ¦     if !ask(hw, slots, WRITE, order.at(), order ¦     if order.at() == 1024 {⏎        let _ = ask(hw, slots, WRITE, 0, order.long() as u64 * 8);⏎        loop {}⏎    }⏎    if !ask(hw, slots, WRITE, order.at(), order
# While the area is made, a write may go past what was looked at.
rv_area ¦ area-blank-unbounded ¦ if order.at() > HEAD || order.long() as u64 / 64 > HEAD - order.at() { ¦ if order.at() > HEAD {
# A flush that the drive did not do counts as done.
rv_area ¦ area-flush-unanswered ¦     if !ask(hw, slots, FLUSH, 0, 0) {⏎        area_lost(medium, &mut slots.line);⏎        return false;⏎    } ¦     let _ = ask(hw, slots, FLUSH, 0, 0);
# A flush from before the last write counts for this one.
rv_area ¦ area-flush-old-answer ¦     area_begin(medium, &mut slots.line, FLUSH, 0, 0);⏎    if !ask(hw, slots, FLUSH ¦     if !ask(hw, slots, FLUSH
# The drive is asked for nothing.
rv_area ¦ area-flush-skipped ¦     if !ask(hw, slots, FLUSH, 0, 0) { ¦     if false {
# A command that failed counts as one that went well.
rv_area ¦ area-wait-failure-hidden ¦             return done < DISK_SLOTS; ¦             return done < 64;
# Another slot's command that is over is taken for the area's.
rv_area ¦ area-wait-any-slot ¦ if done < 64 && done % DISK_SLOTS == AREA_SLOT { ¦ if done < 64 {
# A drive that no longer works is taken for one that did the command.
rv_area ¦ area-wait-dead-drive ¦         if !drive_works(hw, &mut slots.line, &mut slots.state, drive) {⏎            return false; ¦         if !drive_works(hw, &mut slots.line, &mut slots.state, drive) {⏎            return true;
# A command that took too long counts as done.
rv_area ¦ area-wait-late-is-done ¦                 all_over(hw, slots, late);⏎                return false; ¦                 all_over(hw, slots, late);⏎                return true;
# A request is over after its first part.
rv_area ¦ area-ask-first-part ¦         if slots.done[slot] == bytes { ¦         if slots.done[slot] <= bytes {
# The request is for machine 0's partition.
rv_area ¦ area-ask-other-disk ¦     slots.vm[slot] = AREA_DISK; ¦     slots.vm[slot] = 0;
# The parts of a request before this one count as done.
rv_area ¦ area-ask-done-before ¦     slots.done[slot] = 0;⏎    if kind ¦     if kind
# The part that failed is not asked about.
rv_area ¦ area-ask-ignores-wait ¦     if !wait(hw, slots) {⏎        slots ¦     if !wait(hw, slots) && part == 0 {⏎        slots
# The drive had no command to give, and its last answer counts.
rv_area ¦ area-part-not-given ¦     if !slot_go(hw, slots, AREA_SLOT) {⏎        return NOT_DONE;⏎    } ¦     let _ = slot_go(hw, slots, AREA_SLOT);
# One command counts for the whole request.
rv_area ¦ area-part-is-all ¦         return NOT_DONE;⏎    }⏎    part⏎ ¦         return NOT_DONE;⏎    }⏎    slots.all[AREA_SLOT as usize]⏎
# After the drive failed a write, other sectors are written before that is said.
rv_area ¦ area-write-more-after-failure ¦     if !ask(hw, slots, WRITE, order.at(), order.long() as u64 * 8) {⏎        area_lost( ¦     if !ask(hw, slots, WRITE, order.at(), order.long() as u64 * 8) {⏎        let _ = ask(hw, slots, WRITE, order.at().wrapping_add(1), order.long() as u64 * 8);⏎        area_lost(
# The same one step below: the slot's next command, after one that failed, is for the next sector.
rv_area ¦ area-part-more-after-failure ¦     if !wait(hw, slots) {⏎        slots.busy ¦     if !wait(hw, slots) {⏎        slots.sector[AREA_SLOT as usize] = slots.sector[AREA_SLOT as usize].wrapping_add(1);⏎        let _ = slot_go(hw, slots, AREA_SLOT);⏎        slots.busy
# The drive gets a write for the next sector, and the request never ends.
rv_area ¦ area-ask-other-then-hangs ¦     slots.done[slot] = 0;⏎    if kind ¦     slots.done[slot] = 0;⏎    if kind == WRITE {⏎        slots.sector[slot] = at.wrapping_add(1);⏎        let _ = next_part(hw, slots);⏎        loop {}⏎    }⏎    if kind
# The same for a sector that is 1024 further on, where the first volume's map is.
rv_area ¦ area-ask-map-then-hangs ¦     slots.done[slot] = 0;⏎    if kind ¦     slots.done[slot] = 0;⏎    if kind == WRITE {⏎        slots.sector[slot] = at.wrapping_add(1024);⏎        let _ = next_part(hw, slots);⏎        loop {}⏎    }⏎    if kind
# A request to read lets the slot write.
rv_area ¦ area-read-lets-write ¦ area_begin(medium, &mut slots.line, READ, at, ¦ area_begin(medium, &mut slots.line, WRITE, at,
# Outside the proofs (the shared buffer): what a machine writes to its volume is not taken from the buffer.
~rv_vm ¦ vm-volume-not-taken-in ¦ take_in(disks, hw, request.bytes, at); ¦ take_in(disks, hw, 0, at);
# Outside the proofs: a machine's request that ended while the area waited stays as it is (what the drives
# answer the machines is not part of a contract).
~rv_area ¦ area-wait-forgets-others ¦             slots.busy[(done % DISK_SLOTS) as usize] = OVER; ¦             slots.busy[(done % DISK_SLOTS) as usize] = 0;
# Volumes that `load` refused can be used.
rv_area ¦ area-open-refused-usable ¦     volumes.usable = matches!(outcome, Outcome::Done);⏎    outcome⏎}⏎⏎/// Whether the drive ¦     volumes.usable = !matches!(outcome, Outcome::Failed);⏎    outcome⏎}⏎⏎/// Whether the drive
# The counts are for one chunk fewer than there are.
rv_area ¦ area-open-count-short ¦     let outcome = load(&mut area, &mut volumes.work.refs[..chunks as usize], &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.chunks = chunks; ¦     let outcome = load(&mut area, &mut volumes.work.refs[..chunks as usize], &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.chunks = chunks - 1;
# More chunks are taken than there is memory for their counts.
rv_area ¦ area-open-too-many ¦     if chunks == 0 || chunks > COUNTS { ¦     if chunks == 0 {
# The token is not put back: the volumes are left with an area without sectors.
rv_area ¦ area-open-token-lost ¦     if chunks == 0 || chunks > COUNTS {⏎        volumes.medium = area.medium; ¦     if chunks == 0 || chunks > COUNTS {
# The volumes are made anew without a look at what is there.
rv_area ¦ area-format-unasked ¦     if !anyway && !is_blank( ¦     if false && !is_blank(
# The look is taken only when it was not asked for.
rv_area ¦ area-format-asked-wrong ¦     if !anyway && !is_blank( ¦     if anyway && !is_blank(
# Only the first 64 sectors are looked at.
rv_area ¦ area-blank-first-only ¦     while at < HEAD {⏎        *said ¦     while at < 64 {⏎        *said
# The last word of 64 sectors is not looked at.
rv_area ¦ area-blank-last-word ¦         while i < 4096 {⏎            if buffer[i] != 0 { ¦         while i < 4095 {⏎            if buffer[i] != 0 {
# Volumes that a request left half done can still be used.
rv_area ¦ area-create-failed-usable ¦     let outcome = create_volume(&mut area, vol, sectors, lo, hi, &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.usable = !matches!(outcome, Creation::DriveFailed); ¦     let outcome = create_volume(&mut area, vol, sectors, lo, hi, &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.usable = true;
# A clone is made the other way round.
rv_area ¦ area-clone-reversed ¦ [..chunks], from, to, lo, hi, &mut volumes.work.buffer); ¦ [..chunks], to, from, lo, hi, &mut volumes.work.buffer);
# The next sector of the volume is read.
rv_area ¦ area-fetch-next-sector ¦ read_volume(&mut area, vol, sector, ¦ read_volume(&mut area, vol, sector + 1,
# The next volume is written.
rv_area ¦ area-store-next-volume ¦ [..chunks], vol, sector, &volumes.work.words ¦ [..chunks], vol + 1, sector, &volumes.work.words
# A volume that is not there has 0 sectors, as if it were one.
rv_area ¦ area-size-refused-zero ¦         Outcome::Done => sectors,⏎        Outcome::Refused => NO_VOLUME, ¦         Outcome::Done => sectors,⏎        Outcome::Refused => 0,
# Two machines can have one volume.
rv_area ¦ area-attach-twice ¦     if vol >= VOLUMES || whose(&disks.of, vol) < 64 {⏎        return Outcome::Refused;⏎    }⏎    let sectors ¦     if vol >= VOLUMES {⏎        return Outcome::Refused;⏎    }⏎    let sectors
# A machine gets the volume after the one that was named.
rv_area ¦ area-attach-next ¦     disks.of[vm as usize] = vol + 1; ¦     disks.of[vm as usize] = vol + 2;
# A volume that is not there is attached.
rv_area ¦ area-attach-absent ¦     if sectors == NO_VOLUME {⏎        return if disks ¦     if sectors == 0 {⏎        return if disks
# Outside the proofs: the other processors are told of no volume (the words that they share are not part of
# the machine's state).
~rv_area ¦ area-attach-untold ¦     hw_word_put(hw, SIZES + vm, sectors); ¦     hw_word_put(hw, SIZES + vm, 0);
# A machine keeps the volume that was taken from it.
rv_area ¦ area-detach-nothing ¦     disks.of[vm as usize] = 0; ¦     disks.of[vm as usize] = disks.of[vm as usize];
# The last machine is not looked at.
rv_area ¦ area-whose-last ¦     let mut vm: u64 = 0;⏎    while vm < 64 {⏎        if of[vm as usize] == vol + 1 { ¦     let mut vm: u64 = 0;⏎    while vm < 63 {⏎        if of[vm as usize] == vol + 1 {
# A volume that is a machine's disk is deleted.
rv_area ¦ area-erase-in-use ¦     if vol >= VOLUMES || whose(&disks.of, vol) < 64 {⏎        return Outcome::Refused;⏎    }⏎    remove( ¦     if vol >= VOLUMES {⏎        return Outcome::Refused;⏎    }⏎    remove(
# The area is made anew while a machine has a volume.
rv_area ¦ area-renew-in-use ¦     ensures spent { specs.Spent disks.old.volumes → specs.Spent disks.new.volumes }⏎{⏎    let mut vm: usize = 0;⏎    while vm < 64 {⏎        if disks.of[vm] != 0 {⏎            return Outcome::Refused;⏎        }⏎        vm += 1;⏎    }⏎    make_area(&mut disks.volumes, hw, &mut disks.slots, anyway) ¦     ensures spent { specs.Spent disks.old.volumes → specs.Spent disks.new.volumes }⏎{⏎    let mut vm: usize = 0;⏎    while vm < 64 {⏎        if disks.of[vm] == 129 {⏎            return Outcome::Refused;⏎        }⏎        vm += 1;⏎    }⏎    make_area(&mut disks.volumes, hw, &mut disks.slots, anyway)
# A machine's request goes to the next machine's volume.
rv_area ¦ area-serve-next-volume ¦     let vol = mark - 1; ¦     let vol = mark % 128;
# A machine without a volume is told that its request went well.
rv_area ¦ area-serve-none ¦ bytes % 512 != 0 || sector > 0x200_0000) {⏎        return false; ¦ bytes % 512 != 0 || sector > 0x200_0000) {⏎        return true;
# A read writes.
rv_area ¦ area-serve-read-writes ¦     if kind == WRITE {⏎        return store_all( ¦     if kind == READ {⏎        return store_all(
# A request that the drive failed counts as done.
rv_area ¦ area-serve-failure-hidden ¦ store(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return false; ¦ store(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return true;
# The same for a read.
rv_area ¦ area-serve-read-failure-hidden ¦ fetch(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return false; ¦ fetch(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return true;
# A write is said to be done, and the volume was only read.
rv_area ¦ area-serve-write-reads ¦         return store_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count); ¦         return fetch_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count);
# A flush is said to be done, and the drive was not asked to keep anything.
rv_area ¦ area-serve-flush-unasked ¦         return matches!(sync(&mut disks.volumes, hw, &mut disks.slots), Outcome::Done); ¦         return true;
# Or it was, and what the drive said is ignored.
rv_area ¦ area-serve-flush-failure-hidden ¦         return matches!(sync(&mut disks.volumes, hw, &mut disks.slots), Outcome::Done); ¦         let _ = sync(&mut disks.volumes, hw, &mut disks.slots);⏎        return true;
# A write is done after its first piece.
rv_area ¦ area-serve-write-first-piece ¦ store(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return false;⏎        }⏎        done += piece;⏎        if done >= count { ¦ store(volumes, hw, slots, vol, sector + done, piece, done);⏎        if !matches!(outcome, Outcome::Done) {⏎            return false;⏎        }⏎        done += piece;⏎        if done >= 1 {
# The second piece of a write is written over the first.
rv_area ¦ area-serve-write-same-place ¦ store(volumes, hw, slots, vol, sector + done, piece, done); ¦ store(volumes, hw, slots, vol, sector, piece, done);
# The second piece of a read is put over the first.
rv_area ¦ area-serve-read-same-place ¦ fetch(volumes, hw, slots, vol, sector + done, piece, done); ¦ fetch(volumes, hw, slots, vol, sector + done, piece, 0);
# A request that is no whole number of sectors is done but for its end.
rv_area ¦ area-serve-part-sector ¦ bytes > 131072 || bytes % 512 != 0 || sector > 0x200_0000 ¦ bytes > 131072 || sector > 0x200_0000
# After a failure the volumes are used without a new look.
rv_area ¦ area-serve-not-reopened ¦     let vol = mark - 1;⏎    if !disks.volumes.usable && !matches!(open( ¦     let vol = mark - 1;⏎    if false && !matches!(open(
# Outside the proofs: a request across two chunks is given to the store in one piece, which refuses it (that a
# machine's request is done is not part of a contract).
~rv_area ¦ area-serve-one-piece ¦     if left > room { room } else { left } ¦     if left > room + 256 { room } else { left }
# Outside the proofs: every word of a write is the first of the shared buffer (what that buffer holds is not
# part of the machine's state; what is proved of a write begins with the words that were taken from it).
~rv_area ¦ area-serve-first-words ¦         words[i as usize] = hw_buffer_get64(hw, from + i * 8); ¦         words[i as usize] = hw_buffer_get64(hw, from);
# A number that a volume has is given for a new one (killed by `LowestFree` on `unused`).
rv_area ¦ area-unused-first ¦         if sectors == NO_VOLUME {⏎            return vol; ¦         if sectors != NO_VOLUME {⏎            return vol;
# An answer that names another slot counts as this one's.
rv_nvme ¦ nvme-answer-other-slot ¦     let slot = (done >> 32) % 0x1_0000; ¦     let slot = (done >> 33) % 0x1_0000;
# What the drive said is not kept.
rv_nvme ¦ nvme-answer-lost ¦     slots.said[slot as usize] = done; ¦     slots.said[slot as usize] = 0;
# Only one bit of the drive's error is looked at.
rv_nvme ¦ nvme-error-one-bit ¦     slot + if done >> 49 == 0 { ¦     slot + if done >> 63 == 0 {
# What the drive said of the slot's last command stands for the next.
rv_nvme ¦ nvme-old-answer ¦     slots.said[slot as usize] = SILENT;⏎ ¦
# The partition that a command is counted from is machine 0's.
rv_nvme ¦ copy-other-partition ¦     let start = line_place(&slots.line, hw, vm, 0); ¦     let start = line_place(&slots.line, hw, 0, 0);
# A drive's completion for a request that has ended already ends the one that has its slot, or ends it again.
rv_nvme ¦ slot-ends-twice ¦     if slots.busy[slot as usize] != 1 {⏎        return 65 + slot;⏎    }⏎    slots.said ¦     slots.said
# A request that ended still counts as waiting, so it can end again.
rv_nvme ¦ slot-stays-busy ¦     slots.busy[slot as usize] = 0;⏎ ¦
# A drive says that a request ended, but the next slot's is taken off.
rv_nvme ¦ slot-other-ends ¦     slot + if done >> 49 == 0 { 0 } ¦     (slot + 1) % DISK_SLOTS + if done >> 49 == 0 { 0 }
# Of a drive's errors only the first bit is looked at.
rv_nvme ¦ verdict-first-bit ¦     slot + if done >> 49 == 0 { 0 } ¦     slot + if (done >> 49) % 2 == 0 { 0 }
# A request is tried again for ever, if the drive goes on failing it.
rv_nvme ¦ retry-for-ever ¦     if done >> 63 != 0 || tries >= 3 { ¦     if done >> 63 != 0 {
# It is tried again though the drive says not to.
rv_nvme ¦ retry-against-word ¦     if done >> 63 != 0 || tries >= 3 { ¦     if tries >= 3 {
# The tries are not counted.
rv_nvme ¦ retry-uncounted ¦     slots.tries[slot as usize] = tries + 1; ¦     slots.tries[slot as usize] = tries;
# The drive is given addresses from 0 on, not where the buffer is.
rv_nvme ¦ hand-nvme-base ¦     let at = line_at(&slots.line, hw);⏎    let next ¦     let at = 0;⏎    let next
# A read or a write has its two addresses the wrong way round.
rv_nvme ¦ hand-nvme-word ¦ words: [what, 0, 0, from, second, ¦ words: [what, 0, 0, second, from,
# A drive is told that its queues are at the start of memory; or that one is, where it puts what it has done.
rv_nvme ¦ hand-nvme-setup-base ¦     let at = line_at(line, hw);⏎    hw_nvme_put ¦     let at = 0;⏎    hw_nvme_put
# The queue where the drive puts what it has done is said to be past the buffer.
rv_nvme ¦ hand-nvme-done-queue ¦ [0x2_0005, 0, 0, queues + 0x1000, ¦ [0x2_0005, 0, 0, queues + 0x100_1000,
# The count of free chunks takes those in use.
rv_volumes ¦ vol-free-counts-used ¦         if refs[i as usize] == 0 {⏎            free += 1; ¦         if refs[i as usize] == 1 {⏎            free += 1;
# Or leaves out the first.
rv_volumes ¦ vol-free-from-one ¦     let mut free: u64 = 0;⏎    let mut i: u64 = 0; ¦     let mut free: u64 = 0;⏎    let mut i: u64 = 1;
# A machine's request is served from another machine's memory.
rv_vm ¦ vm-volume-other-memory ¦         let base = hw_vm_at(hw, vm % 64);⏎        let size = hw_vm_long(hw, vm % 64);⏎        if takes(hw, vm) && vm_fits(layout, base, size) {⏎            let its ¦         let base = hw_vm_at(hw, 0);⏎        let size = hw_vm_long(hw, 0);⏎        if takes(hw, vm) && vm_fits(layout, base, size) {⏎            let its
# A machine that does not fit its place has its rings read all the same.
rv_vm ¦ vm-volume-unfit ¦ if takes(hw, vm) && vm_fits(layout, base, size) {⏎            let its ¦ if takes(hw, vm) {⏎            let its
# A machine is told that its volume was flushed though that failed.
rv_vm ¦ vm-volume-failure-hidden ¦ VOLUME_SLOT, if good { VOLUME_SLOT } else { 64 }); ¦ VOLUME_SLOT, if good { VOLUME_SLOT } else { request.slot });
# A machine's request gets a slot of the volumes' area.
rv_vm ¦ vm-slot-of-area ¦     while slot < MACHINE_SLOTS {⏎        if slots.busy[slot as usize] == 0 && slots ¦     while slot < DISK_SLOTS {⏎        if slots.busy[slot as usize] == 0 && slots
# A request that the drive did not get again is left waiting, though no drive has it.
rv_vm ¦ retry-not-given ¦     if !more || !give_part(hw, slots, slot) { ¦     if !more {
# A slot is used again while a drive that did not stop still has a command in it.
rv_vm ¦ vm-slot-still-with-drive ¦             if line_has(&slots.line, slot) == 0 && !usb_loose(hw, slot) { ¦             if !usb_loose(hw, slot) {
# The requests that a drive has which neither answers nor stops are never over for their machines.
rv_vm ¦ vm-hung-keeps-requests ¦             if stopped < DRIVES || drive_hung(slots, drive) { ¦             if stopped < DRIVES || drive_hung(slots, stopped) {
# Of a hung drive no request is ended, as it is taken for the one that stopped, which is none.
rv_vm ¦ vm-hung-ends-none ¦ drive_ends(hw, layout, turns, slots, drive); ¦ drive_ends(hw, layout, turns, slots, stopped);
# A machine's request to a hung drive takes a slot, and waits.
rv_vm ¦ vm-hung-takes-slot ¦     if drive_hung(slots, drive_of(hw, vm)) { ¦     if drive_hung(slots, drive_of(hw, vm)) && vm == 0 {
# Outside the proofs: it is never looked at again whether such a drive has stopped, so it is not used again (that it is
# looked at is not part of a contract).
~rv_vm ¦ vm-hung-for-good ¦         drive_over(hw, slots, drive);⏎ ¦
# Outside the proofs: a drive's request that ended while the volumes waited is never looked at (that a
# machine gets its answer is not part of a contract).
~rv_vm ¦ vm-over-forgotten ¦         if slots.busy[slot as usize] == OVER { ¦         if slots.busy[slot as usize] == OVER && false {
# The volumes are said to be ready when they are not.
rv_shell ¦ shell-volumes-unready ¦     if disks.volumes.usable {⏎        return true;⏎    } ¦     if !disks.volumes.usable {⏎        return true;⏎    }
# A failure is told as success.
rv_shell ¦ shell-outcome-hidden ¦         Outcome::Refused => {⏎            put_text(hw, refused);⏎            NOT_SO ¦         Outcome::Refused => {⏎            put_text(hw, refused);⏎            DONE
# A text is written to the next volume.
rv_shell ¦ shell-write-next-volume ¦ store_sectors(&mut disks.volumes, hw, &mut disks.slots, vol, sector, 1, 0); ¦ store_sectors(&mut disks.volumes, hw, &mut disks.slots, vol + 1, sector, 1, 0);
# `vm clone` copies the volume after the one that the machine has.
rv_shell ¦ shell-clone-next-volume ¦     let from = disks.of[number as usize] - 1; ¦     let from = disks.of[number as usize] - 0;
# `vm clone` gives the new machine as many MiB as the other has processors, and the other way round.
rv_shell ¦ shell-clone-swapped ¦     let new = add(hw, vms, vms.size[number as usize], vms.vcpus[number as usize], lo, hi); ¦     let new = add(hw, vms, vms.vcpus[number as usize], vms.size[number as usize], lo, hi);
# `vm clone` gives the clone to the machine that it copies, not to the new one.
rv_shell ¦ shell-clone-to-source ¦     give(disks, hw, new as u64, to, sectors); ¦     give(disks, hw, number, to, sectors);
# `vm clone` takes the memory of the machine that it copies.
rv_shell ¦ shell-clone-stops-source ¦     forget(hw, new as u64);⏎    set_bare(disks, hw, new as u64, true);⏎    give( ¦     vms.state[number as usize] = ABSENT;⏎    set_bare(disks, hw, new as u64, true);⏎    give(
# `vm clone` makes a machine and a volume, and the machine does not get it, but the one that it was made from.
rv_shell ¦ shell-clone-not-given ¦     give(disks, hw, new as u64, to, sectors); ¦     give(disks, hw, new as u64, from, sectors);
# `vm clone` leaves the new machine there, without a disk, if the volume could not be cloned.
rv_shell ¦ shell-clone-half ¦         remove(vms, new);⏎        if told ¦         if told
# `vm clone` says that it is done, and the volume could not be cloned.
rv_shell ¦ shell-clone-failure-hidden ¦         return told;⏎    }⏎    graph_put(graph, trial); ¦         return DONE;⏎    }⏎    graph_put(graph, trial);
# `vm clone` of a machine that is not there, as another one is looked at to see that.
rv_shell ¦ shell-clone-of-none ¦     if vms.state[number as usize] == ABSENT {⏎        tell_bad_vm(hw, number); ¦     if vms.state[(number % 32) as usize] == ABSENT {⏎        tell_bad_vm(hw, number);
# The command `vm clone` does nothing and says that it is done.
rv_shell ¦ shell-clone-not-called ¦         shell.told = clone_vm(hw, &mut shell.vms, &mut shell.trial, &mut shell.wires.graph, disks, target, lo, hi); ¦         shell.told = DONE;
# It clones the machine after the one that was named.
rv_shell ¦ shell-clone-next-machine ¦         shell.told = clone_vm(hw, &mut shell.vms, &mut shell.trial, &mut shell.wires.graph, disks, target, lo, hi); ¦         shell.told = clone_vm(hw, &mut shell.vms, &mut shell.trial, &mut shell.wires.graph, disks, target + 1, lo, hi);
# `stor format` overwrites whatever is there without the word `anyway`.
rv_shell ¦ shell-format-always-anyway ¦         let outcome = renew(disks, hw, anyway); ¦         let outcome = renew(disks, hw, true);
# `stor format` does nothing and says that it is done.
rv_shell ¦ shell-format-not-called ¦         let outcome = renew(disks, hw, anyway); ¦         let outcome = Outcome::Done;
# It is done with any word after it.
rv_shell ¦ shell-format-any-word ¦         if fresh && start2 < len && !is_word( ¦         if false && !is_word(
# `stor` does nothing and says that it is done.
rv_shell ¦ shell-volume-not-called ¦         shell.told = volume_command(hw, &shell.vms, disks, &mut shell.info, &shell.typed.bytes, len, end); ¦         shell.told = DONE;
# `stor clone` takes the volume to copy for the new one.
rv_shell ¦ shell-volume-clone-swapped ¦ copy_named(&mut disks.volumes, hw, &mut disks.slots, src, dst, lo, hi); ¦ copy_named(&mut disks.volumes, hw, &mut disks.slots, dst, src, lo, hi);
# `stor create` makes one of as many sectors as MiB were asked for.
rv_shell ¦ shell-volume-create-short ¦ make_named(&mut disks.volumes, hw, &mut disks.slots, vol, second * 2048, lo, hi); ¦ make_named(&mut disks.volumes, hw, &mut disks.slots, vol, second, lo, hi);
# `stor delete` removes the volume after the one that was named.
rv_shell ¦ shell-volume-delete-next ¦         let outcome = erase(disks, hw, vol); ¦         let outcome = erase(disks, hw, vol + 1);
# ---- The volumes' area on a USB disk (rv_usb) ----

# The disk gets the number of the command before.
rv_usb ¦ stick-tag-other ¦         0x4342_5355 + tag * 0x1_0000_0000, ¦         0x4342_5355 + (tag ^ 1) * 0x1_0000_0000,
# The disk is told that the data goes the other way.
rv_usb ¦ stick-way-swapped ¦     let way: u64 = if into { 0x80 } else { 0 }; ¦     let way: u64 = if into { 0 } else { 0x80 };
# The upper bytes of the sector are left out.
rv_usb ¦ stick-sector-cut ¦         first / 256 + second % 256 * 0x100_0000_0000_0000, ¦         first / 256 % 0x1000_0000 + second % 256 * 0x100_0000_0000_0000,
# The flush is a command that flushes nothing (TEST UNIT READY).
rv_usb ¦ stick-flush-is-nothing ¦ wrap(tag, 0, false, 10, 0x35, 0); ¦ wrap(tag, 0, false, 10, 0, 0);
# The command to the disk writes where the line has a read.
rv_usb ¦ stick-reads-write ¦ sectors_first(sector, count, kind == WRITE); ¦ sectors_first(sector, count, kind != WRITE);
# The disk is told of the sector after the one that the line has.
rv_usb ¦ stick-next-sector ¦     let sector = words[5];⏎ ¦     let sector = words[5] + 1;⏎
# The disk is told of one sector fewer than the line has.
rv_usb ¦ stick-one-less ¦     let count = words[6] + 1;⏎ ¦     let count = words[6];⏎
# Commands that need 16 bytes are said to have 10.
rv_usb ¦ stick-far-short ¦     let long = if sector < 0xffff_0000 { 10 } else { 16 };⏎    let to ¦     let long = 10;⏎    let to
# The controller moves one byte less than the sectors have.
rv_usb ¦ stick-entry-short ¦ out.at, entry, moves.at, count * 512 + bits ¦ out.at, entry, moves.at, count * 512 - 1 + bits
# The data's entry goes over that of the command.
rv_usb ¦ stick-entry-same-place ¦ out.at, entry, moves.at, count ¦ out.at, entry, out.at, count
# A read's data has its entry in the ring for what goes out.
rv_usb ¦ stick-data-other-ring ¦ next_place(hw, board, device, OUTWARD), two: next_place(hw, board, device, INWARD) } ¦ next_place(hw, board, device, OUTWARD), two: next_place(hw, board, device, OUTWARD) }
# The disk's answer is asked for before the data went.
rv_usb ¦ stick-ask-early ¦     let moved = !data || hears(hw, board, &mut errand, device, MOVED, since, LATE) && is_whole(stick_heard(&errand, MOVED)); ¦     let moved = !data || hears(hw, board, &mut errand, device, MOVED, since, LATE) || true;
# It counts as heard as soon as anything is said.
rv_usb ¦ stick-heard-any ¦         if stick_heard(&*errand, which) != 0 { ¦         if stick_heard(&*errand, which) != 0 || stick_second(&now) != 0 {
# To wait too long counts as an answer.
rv_usb ¦ stick-late-is-heard ¦ get(hw, device, CODES + OUTWARD) > 257 {⏎            return false; ¦ get(hw, device, CODES + OUTWARD) > 257 {⏎            return true;
# An entry that the controller gave up counts as done.
rv_usb ¦ stick-error-is-whole ¦     (word >> 24) % 256 == 1 && word % 0x100_0000 == 0 ¦     word % 0x100_0000 == 0
# So does one that moved less.
rv_usb ¦ stick-short-is-whole ¦     (word >> 24) % 256 == 1 && word % 0x100_0000 == 0 ¦     (word >> 24) % 256 == 1
# The disk's answer is read though it did not come whole.
rv_usb ¦ stick-answer-cut ¦     if !hears(hw, board, errand, device, CAME, since, LATE) || !is_whole(stick_heard(&*errand, CAME)) { ¦     if !hears(hw, board, errand, device, CAME, since, LATE) {
# An answer to another command counts as this one's.
rv_usb ¦ stick-answer-other-tag ¦     stick_said(&*errand, hw, 0) == 0x5342_5355 + tag * 0x1_0000_0000 ¦     stick_said(&*errand, hw, 0) % 0x1_0000_0000 == 0x5342_5355
# An answer without its mark counts.
rv_usb ¦ stick-answer-no-mark ¦     stick_said(&*errand, hw, 0) == 0x5342_5355 + tag * 0x1_0000_0000 ¦     stick_said(&*errand, hw, 0) >> 32 == tag
# That the disk failed is not looked at.
rv_usb ¦ stick-status-ignored ¦     stick_said(errand, hw, 1) % 0x100_0000_0000 == 0 && ¦     stick_said(errand, hw, 1) % 0x1_0000_0000 == 0 &&
# That the disk did less than it was told is not looked at.
rv_usb ¦ stick-rest-ignored ¦     stick_said(errand, hw, 1) % 0x100_0000_0000 == 0 && ¦     (stick_said(errand, hw, 1) >> 32) % 256 == 0 &&
# How much the controller moved is not looked at.
rv_usb ¦ stick-moved-ignored ¦  == 0 && (!moves || is_whole(stick_heard(errand, MOVED))) ¦  == 0
# The disk's error, whatever it is, is taken for a flush that it does not know.
rv_usb ¦ stick-refused-any ¦     if stick_said(errand, hw, 1) % 0x100_0000_0000 != 0x1_0000_0000 || get ¦     if stick_said(errand, hw, 1) % 0x100_0000_0000 == 0 || get
# A failed flush counts as done, whatever the reason that the disk gives.
rv_usb ¦ stick-reason-ignored ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 128 == 0x70 && first >> 56 >= 10
# A flush refused for a wrong field, not since it is unknown, counts as done.
rv_usb ¦ stick-reason-half ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 != 0
# An error of the last command counts as this one's.
rv_usb ¦ stick-reason-old ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 126 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20
# The reason is read though the disk did not give one.
rv_usb ¦ stick-reason-not-given ¦  || !went(hw, &why, true) {⏎        return false;⏎    }⏎    let first ¦  {⏎        return false;⏎    }⏎    let first
# A write that failed counts as done if the disk says that it does not know it.
rv_usb ¦ stick-write-unknown ¦         if !data && unknown(hw, board, line, &errand, ends, device, since) { ¦         if unknown(hw, board, line, &errand, ends, device, since) {
# A command that failed counts as done.
rv_usb ¦ stick-failure-hidden ¦         if went(hw, &errand, data) {⏎ ¦         let _ = went(hw, &errand, data);⏎        if true {⏎
# The area's slot is free though the controller did not let go of the disk.
rv_usb ¦ stick-clear-unheard ¦     hears(hw, board, errand, device, LET_GO, since, PARTING) && (stick_heard(&*errand, LET_GO) >> 24) % 256 == 1 ¦     hears(hw, board, errand, device, LET_GO, since, PARTING)
# The controller is told to let go of the next device.
rv_usb ¦ stick-drop-next ¦ DISABLE + (device + 1) * 0x100_0000_0000_0000 + ¦ DISABLE + (device + 2) * 0x100_0000_0000_0000 +
# The area's command is given while the slot still has one.
rv_usb ¦ stick-over-old-command ¦     if left || device >= MOST || line_has(&slots.line, AREA_SLOT) != 0 { ¦     if left || device >= MOST {
# The disk is asked though there is nothing to ask it.
rv_usb ¦ stick-part-unfit ¦     if !free || !next.some || ¦     if !free ||
# A part that failed counts as done.
rv_usb ¦ stick-part-failure-hidden ¦         hw_word_put(hw, LEFT_US, 0);⏎        return NOT_DONE;⏎    }⏎    long( ¦         hw_word_put(hw, LEFT_US, 0);⏎    }⏎    long(
# More counts as done than the command was for.
rv_usb ¦ stick-long-one-more ¦     if words[0] % 0x1_0000 == FLUSH { 0 } else { (words[6] + 1) * 512 } ¦     if words[0] % 0x1_0000 == FLUSH { 0 } else { (words[6] + 2) * 512 }
# The area's request is for another partition than the area.
rv_usb ¦ stick-other-partition ¦     let start = line_place(&slots.line, hw, AREA_DISK, 0); ¦     let start = line_place(&slots.line, hw, 0, 0);
# It is for the start of the disk, where the table of partitions is.
rv_usb ¦ stick-disk-start ¦     let start = line_place(&slots.line, hw, AREA_DISK, 0); ¦     let start = 0;
# The end of the area is not looked at.
rv_usb ¦ stick-past-end ¦     let sectors = line_sectors(&slots.line, hw, AREA_DISK); ¦     let sectors = 0x1_0000_0000_0000;
# The area is taken for one on a USB disk when it is on another drive.
rv_usb ¦ stick-not-usb ¦ line_place(&slots.line, hw, AREA_DISK, 1) != 5 { ¦ line_place(&slots.line, hw, AREA_DISK, 1) == 0 {
# The next part begins where the last one did.
rv_usb ¦ stick-first-part ¦ slots.sector[slot], slots.all[slot], done, most, at) ¦ slots.sector[slot], slots.all[slot], 0, most, at)
# A machine's request that ended while the area waited is lost: the area's own slot is changed for it.
rv_usb ¦ stick-quiet-changes-area ¦             slots.part[slot as usize] = usb_part(&*slots, slot); ¦             slots.part[slot as usize] = usb_part(&*slots, slot);⏎            slots.done[AREA_SLOT as usize] = 0;
# A command's memory goes on past where the next 64 KiB begin, which no entry for the controller may.
rv_usb ¦ stick-past-64k ¦     let most = 0x1_0000 - (at + slot_buffer(AREA_SLOT) + done) % 0x1_0000; ¦     let most = 0x1_0000;
# While the area's disk does a command, its own end is told to go on, as if it were a keyboard's.
rv_usb ¦ stick-beside-own ¦         if other != device && get(hw, other, KIND) == KEYBOARD { ¦         if get(hw, other, KIND) == KEYBOARD {
# The disk's end is told to go on in the place of the keyboard's.
rv_usb ¦ stick-beside-disk ¦                     stick_beside(errand, hw, other, end, ¦                     stick_beside(errand, hw, device, end,
# The entry for the keyboard is put in the ring of the disk that does the command, which then waits for ever.
rv_usb ¦ stick-beside-disk-ring ¦                     let place = next_place(hw, board, other, INWARD);⏎ ¦                     let place = next_place(hw, board, device % MOST, INWARD);⏎
# The entry for the keyboard is for more bytes than a report has room for.
rv_usb ¦ stick-beside-long ¦ end, place.at, 8 + NORMAL + TELL ¦ end, place.at, 4096 + NORMAL + TELL
# Outside the proofs: what is typed while a disk does a command is not noted, and lost (the driver's words are no part of the
# machine's state; tools/usb-io.py sees it).
~rv_usb ¦ x-usb-keys-lost ¦         beside(hw, board, &*errand, device);⏎ ¦ ⏎
# Outside the proofs: a keyboard is asked for more of a controller that was given up (the same).
~rv_usb ¦ x-usb-beside-dead ¦                 if hw_word_get(hw, STATE) == WORKS {⏎                    let place ¦                 if true {⏎                    let place
# Outside the proofs: machines' requests go on to a slow drive though a key waits to be shown (how soon is in no contract; tools/usb-io.py
# --two sees it).
~rv_vm ¦ x-vm-keys-wait ¦     let mut served = usb_typed(hw) && keys < MOST_KEYS; ¦     let mut served = false;
# Outside the proofs: the first machine always comes first, so while keys are typed no other machine's volume gets a turn (which machine is
# served is in no contract; tools/usb-io.py --two sees it).
~rv_vm ¦ x-vm-first-first ¦     let turn = hw_word_get(hw, VOLUME_TURN) % 64; ¦     let turn = 0;
# Outside the proofs: the area's requests go on after its disk went away and came back, maybe with something else on it (what
# is plugged in is not part of the machine's state).
~rv_usb ¦ x-stick-back-unseen ¦     if left || device >= MOST || ¦     if left && device >= MOST || device >= MOST ||
# Outside the proofs: a second disk with the same table of partitions takes the place of the first (the same).
~rv_usb ¦ x-stick-second-disk ¦                 if (now >= MOST || now == device) && ¦                 if now <= MOST &&
# Outside the proofs: the area does not wait until the disk is done with a machine's request (the machines' requests to a USB
# disk are not in the line).
~rv_usb ¦ x-stick-not-quiet ¦         if now == 0 || now > DISK_SLOTS { ¦         if now <= DISK_SLOTS || now > DISK_SLOTS {
# Outside the proofs: the disk is not reset after a failure (the ports are not part of the machine's state).
~rv_usb ¦ x-stick-not-reset ¦         put(hw, device, LET, 1);⏎    }⏎    renew(hw, board, on, device);⏎ ¦         put(hw, device, LET, 1);⏎    }⏎
# Outside the proofs: the controller is not told of the area's command (that a command is ever done is not part of a contract).
~rv_usb ¦ x-stick-bell-unrung ¦     stick_send(line, errand, hw, device, words, &parts);⏎    stick_bell(ends, hw, REST_OUT);⏎ ¦     stick_send(line, errand, hw, device, words, &parts);⏎
# What the disk did not do counts as done, a sector at a time.
rv_area ¦ area-usb-part-hidden ¦         return stick_part(hw, slots); ¦         let _ = stick_part(hw, slots);⏎        return 512;
# Outside the proofs: a USB disk's area is asked of an NVMe drive, which then refuses it, so the volumes cannot be used (that a
# request is done is not part of a contract).
~rv_area ¦ x-area-usb-not-used ¦     if usb_has(hw, AREA_DISK) {⏎        return stick_part ¦     if false && usb_has(hw, AREA_DISK) {⏎        return stick_part
# The controller is not told to let go of the disk, and the area's slot is free all the same.
rv_usb ¦ stick-drop-unsaid ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && rests(hw, board, errand, &*ends, device, REST_OUT, since) && drops(hw, board, errand, ends, device, since) { ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && rests(hw, board, errand, &*ends, device, REST_OUT, since) {
# No entry tells the controller to let go of the disk, though ratvisor waits for that to be done.
rv_usb ¦ stick-drop-entry-missing ¦     stick_drop(errand, &*ends, place.at, DISABLE + (device + 1) * 0x100_0000_0000_0000 + place.mark * 0x1_0000_0000);⏎ ¦ 
# The controller is told to let go of the disk while its ends for data may still move some.
rv_usb ¦ stick-ends-run ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && rests(hw, board, errand, &*ends, device, REST_OUT, since) && drops(hw, board, errand, ends, device, since) { ¦     if drops(hw, board, errand, ends, device, since) {
# Only the end outward is stopped before that.
rv_usb ¦ stick-end-in-runs ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && rests(hw, board, errand, &*ends, device, REST_OUT, since) && drops(hw, board, errand, ends, device, since) { ¦     if rests(hw, board, errand, &*ends, device, REST_OUT, since) && drops(hw, board, errand, ends, device, since) {
# Only the end inward is stopped before that.
rv_usb ¦ stick-end-out-runs ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && rests(hw, board, errand, &*ends, device, REST_OUT, since) && drops(hw, board, errand, ends, device, since) { ¦     if rests(hw, board, errand, &*ends, device, REST_IN, since) && drops(hw, board, errand, ends, device, since) {
# An end counts as stopped though the controller refused to stop it.
rv_usb ¦ stick-end-refused ¦         if code == 1 {⏎            return true; ¦         if code != 0 {⏎            return true;
# The end of the next device is stopped.
rv_usb ¦ stick-end-other-device ¦ kind * 0x400_0000_0000 + (device + 1) * 0x100_0000_0000_0000 ¦ kind * 0x400_0000_0000 + (device + 2) * 0x100_0000_0000_0000
# The first end is stopped, not the one for data.
rv_usb ¦ stick-end-first ¦ end * 0x1_0000_0000_0000 + place.mark ¦ 0x1_0000_0000_0000 + place.mark
# An event about any entry counts as one about the errand's.
rv_usb ¦ stick-note-other-place ¦ first / 16 * 16 == base + at && (second ¦ first / 16 * 16 >= base && (second
# So does one of another kind, such as that a port changed.
rv_usb ¦ stick-note-other-kind ¦  && (second >> 42) % 64 == kind⏎ ¦ ⏎
# So does one that names another device (the review's: a command that is done, with the place of this one).
rv_usb ¦ stick-note-other-device ¦ % 64 == kind⏎        && second >> 56 == device + 1⏎ ¦ % 64 == kind⏎
# The data's entry of a write goes over that of its command, and only that of a write.
rv_usb ¦ stick-write-same-place ¦ out.at, entry, moves.at, count ¦ out.at, entry, if kind == WRITE { out.at } else { moves.at }, count
# The two places for a write are one.
rv_usb ¦ stick-pair-same ¦ two: Place { at: at + second.at * 16, mark: second.mark } ¦ two: Place { at: at + n * 16, mark: second.mark }
# The answer's entry may be where one of this errand is already.
rv_usb ¦ stick-answer-stale-place ¦     if !fresh(&*errand, place.at) {⏎        return false;⏎    }⏎    stick_ask( ¦     let _ = fresh(&*errand, place.at);⏎    stick_ask(
# The same of the entry by which the controller lets go of the disk.
rv_usb ¦ stick-drop-stale-place ¦     if !fresh(&*errand, place.at) {⏎        return false;⏎    }⏎    stick_drop( ¦     let _ = fresh(&*errand, place.at);⏎    stick_drop(
# Only the place of the errand's data is looked at for that.
rv_usb ¦ stick-fresh-first-only ¦     stick_place(errand, 0) != at && stick_place(errand, 1) != at && stick_place(errand, 2) != at && stick_place(errand, 3) != at⏎        && stick_place(errand, 4) != at ¦     stick_place(errand, 0) != at
# A flush that is not allowed (0x20, and then 2) counts as one that the disk does not know.
rv_usb ¦ stick-reason-denied ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 256 == 0x20
# The code is read though the disk says that its reason ends before it.
rv_usb ¦ stick-reason-short ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && (second >> 32) % 0x1_0000 == 0x20
# The class of the reason is not looked at.
rv_usb ¦ stick-reason-class ¦     first % 128 == 0x70 && (first >> 16) % 16 == 5 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20 ¦     first % 128 == 0x70 && first >> 56 >= 10 && (second >> 32) % 0x1_0000 == 0x20
# That something is left of a refused flush is not looked at.
rv_usb ¦ stick-unknown-rest ¦     if stick_said(errand, hw, 1) % 0x100_0000_0000 != 0x1_0000_0000 || get ¦     if (stick_said(errand, hw, 1) >> 32) % 256 != 1 || get
# `stor format` does not write the area's name.
rv_volumes ¦ volumes-name-unwritten ¦     words[2] = name;⏎ ¦ 
# It writes another than the one it was given.
rv_volumes ¦ volumes-name-other ¦     let words = area_words(chunks, name); ¦     let words = area_words(chunks, name ^ 1);
# The name may be 0, which is that of an area without one.
rv_area ¦ area-name-zero ¦     if name == 0 { 1 } else { name } ¦     name
# Outside the proofs: a disk whose volumes have another name takes the place of the area's (what is plugged in is not part of the
# machine's state; tools/volumes-usb.py sees it).
~rv_usb ¦ x-stick-any-name ¦     if name != hw_word_get(hw, NAMING) {⏎        return false; ¦     if name != hw_word_get(hw, NAMING) {⏎        return true;
# Outside the proofs: so does one without a name (the same).
~rv_usb ¦ x-stick-no-name ¦     if name == 0 {⏎        return false;⏎    }⏎    if name == named ¦     if name == named
# Outside the proofs: ratvisor does not keep the name that it gave the area, so the disk is not known when it comes back (the same).
~rv_area ¦ x-area-name-untold ¦         area_named(hw, name, true);⏎ ¦ 
# Outside the proofs: a disk that says that it keeps what is written for a while is believed that it does not know how to flush (what a
# disk says of itself is not part of the machine's state; tools/volumes-odd.py sees it).
~rv_usb ¦ x-stick-keeps-ignored ¦  != 0x1_0000_0000 || get(hw, device, KEEPS) != NO { ¦  != 0x1_0000_0000 {
# Outside the proofs: a device that was not let go of yet is let go of while its ends for data may run (what `forget` does is not
# part of a contract).
~rv_usb ¦ x-usb-forget-running ¦  let_go == 0 && all_idle(hw, board, device) && went_well( ¦  let_go == 0 && went_well(
# Outside the proofs: the controller goes on though it did not let go of a device (the same).
~rv_usb ¦ x-usb-forget-runs-on ¦         remark(hw, MUTE, DISABLE | (device + 1) << 56);⏎        give_up(hw);⏎ ¦         remark(hw, MUTE, DISABLE | (device + 1) << 56);⏎
# Outside the proofs: an earlier command that is done counts as the one that is waited for (the same).
~rv_usb ¦ x-usb-command-any ¦         if place == hw_word_get(hw, WANTED) { ¦         if place != 0 {
# Outside the proofs: the disk has its 30 s once more for the answer (time is not part of a contract; tools/volumes-odd.py sees it).
~rv_usb ¦ x-stick-late-twice ¦ device, MOVED, since, LATE) && is_whole(stick_heard(&errand, MOVED));⏎ ¦ device, MOVED, since, LATE) && is_whole(stick_heard(&errand, MOVED));⏎    let since = hw_tsc(hw);⏎
# Both of the ends that are stopped before the controller lets go are the one inward.
rv_usb ¦ stick-same-end ¦     let mut ends = stick_ends(slots, &inward, &outward);⏎ ¦     let mut ends = stick_ends(slots, &inward, &inward);⏎
# The end inward is taken for the one outward, and that for this.
rv_usb ¦ stick-ends-swapped ¦     let mut ends = stick_ends(slots, &inward, &outward);⏎ ¦     let mut ends = stick_ends(slots, &outward, &inward);⏎
# The controller is asked twice about the end inward, and not about the one outward.
rv_usb ¦ stick-end-looked-twice ¦     let outward = stick_look(hw, device, two); ¦     let outward = stick_look(hw, device, one);
# What kind the ends are for the controller is not looked at.
rv_usb ¦ stick-end-any-kind ¦     stick_kind(inward) == 6 && stick_kind(outward) == 2 && one % 2 == 1 && two % 2 == 0 && ¦     one % 2 == 1 && two % 2 == 0 &&
# Whether their numbers are those of an end inward and one outward is not looked at.
rv_usb ¦ stick-end-any-number ¦     stick_kind(inward) == 6 && stick_kind(outward) == 2 && one % 2 == 1 && two % 2 == 0 && ¦     stick_kind(inward) == 6 && stick_kind(outward) == 2 &&
# The ends are not looked at before the command is given.
rv_usb ¦ stick-ends-unlooked ¦  || !bulk(&inward, &outward, one, two) { ¦  {
# The end outward is told to go on after it was stopped, and before the controller lets go of the disk.
# (The way that is for the machines' requests, `stick_other`, needs a `Bells`, which the code here has not. One that it makes
# up does not compile, so that is no mutant. Nor has it the slots, so it cannot make another `Ends`, which would count anew.)
rv_usb ¦ stick-end-goes-on ¦     stick_drop(errand, &*ends, place.at, ¦     stick_bell(ends, hw, REST_OUT);⏎    stick_drop(errand, &*ends, place.at,
# The first end is told, as if it was the one outward.
rv_usb ¦ stick-first-goes-on ¦         stick_ring(hw, 0, 0);⏎        if !hears(hw, board, errand, device, which ¦         stick_ring(hw, 0, 3);⏎        if !hears(hw, board, errand, device, which
# The place where an end is to go on is given with the commands that have none, and not with the one that says it.
rv_usb ¦ stick-goes-on-swapped ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at + next.mark } else { 0 } ¦     if kind != 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at + next.mark } else { 0 }
# The controller is told that an end goes on at 0.
rv_usb ¦ stick-goes-on-nowhere ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at + next.mark } else { 0 } ¦     0
# Without the mark that an entry has there.
rv_usb ¦ stick-goes-on-no-mark ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at + next.mark } else { 0 } ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at } else { 0 }
# With the place counted from where the shared memory begins, not as an address.
rv_usb ¦ stick-goes-on-no-base ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { base + next.at + next.mark } else { 0 } ¦     if kind == 16 && next.at < 0x1_0000_0000 && next.mark < 2 { next.at + next.mark } else { 0 }
# An end goes on in the ring of the other end.
rv_usb ¦ stick-goes-on-other-ring ¦         let next = place_now(hw, device, ring); ¦         let next = place_now(hw, device, 3 - ring);
# The area's name counts as read though the disk did not say it.
rv_area ¦ area-name-seen-hidden ¦     if !area.read(0, &mut words) {⏎        return false; ¦     if !area.read(0, &mut words) {⏎        return true;
# That the drive did not say what the area has is not told.
rv_volumes ¦ vol-chunks-always-said ¦     *said = disk.read(0, &mut words);⏎    if !*said || ¦     if !disk.read(0, &mut words) ||
# The area counts as one without volumes though the drive did not say what it has.
rv_area ¦ area-open-none-unsaid ¦         return if said { Outcome::Refused } else { Outcome::Failed };⏎    }⏎    let outcome = load( ¦         return Outcome::Refused;⏎    }⏎    let outcome = load(
# The partition counts as not empty though the drive did not say what it has.
rv_area ¦ area-format-full-unsaid ¦         return if said { Outcome::Refused } else { Outcome::Failed };⏎    }⏎    let mut kept = false; ¦         return Outcome::Refused;⏎    }⏎    let mut kept = false;
# Outside the proofs: a disk that is not where the firmware found the area is taken for that one (the same; tools/volumes-odd.py --two sees it).
~rv_usb ¦ x-stick-any-port ¦     if first && (ports == 0 || ports_of(hw, device) != ports) { ¦     if first && ports_of(hw, device) == 0 {
# Outside the proofs: the name of a `format` that failed is not kept, so that the next one that fails loses it (the same; --twice sees it).
~rv_usb ¦ x-stick-name-lost ¦     hw_word_put(hw, NAMED, name);⏎    hw_word_put(hw, NAMING, named);⏎    true ¦     true
# Outside the proofs: the name that the area has is not looked at before it gets another (the same).
~rv_area ¦ x-area-name-unseen ¦         area_seen(hw, words[2]);⏎ ¦ 
# Outside the proofs: a disk that does not say whether it keeps what is written for a while is taken for one that does not (the same; --silent sees
# it).
~rv_usb ¦ x-stick-silent-is-no ¦  != 0x1_0000_0000 || get(hw, device, KEEPS) != NO { ¦  != 0x1_0000_0000 || get(hw, device, KEEPS) == YES {
# Outside the proofs: that a disk said once that it keeps what is written for a while is forgotten when it is reset (the same).
~rv_usb ¦ x-stick-keeps-forgotten ¦     } else if bit(known, vm % 64) {⏎        put(hw, device, KEEPS, YES);⏎    } ¦     }
# Outside the proofs: the answer is waited for though the end stalled that was to say why, so for all of the 30 s (time is not part of a contract;
# tools/volumes-odd.py sees it).
~rv_usb ¦ x-stick-sense-stalled ¦  || !is_whole(stick_heard(&why, MOVED)) || !answers ¦  || !answers
# Outside the proofs: a device on port 64 is not reset (the ports are not part of the machine's state).
~rv_usb ¦ x-usb-port-64 ¦     let port = get(hw, device, PORT);⏎    if port == 0 || ¦     let port = get(hw, device, PORT) % 64;⏎    if port == 0 ||
# Outside the proofs: the controller counts as stopped though it does not say so (devices are not part of the machine's state).
~rv_usb ¦ x-usb-stands-unasked ¦     state != 0xffff_ffff && bit(state, 0) ¦     state != 0xffff_ffff || bit(state, 0)
# Outside the proofs: an end counts as at rest though the controller refused all that would say so (the same).
~rv_usb ¦ x-usb-idle-refused ¦     went_well(command(hw, board, next, MOVE | slot))⏎ ¦     command(hw, board, next, MOVE | slot) != 0⏎
# Outside the proofs: a buffer is used again that a USB controller which did not stop may still reach for (the same).
~rv_vm ¦ x-vm-slot-loose ¦  && !usb_loose(hw, slot) { ¦  {
# The same of the end inward.
rv_usb ¦ stick-end-goes-on-in ¦     stick_drop(errand, &*ends, place.at, ¦     stick_bell(ends, hw, REST_IN);⏎    stick_drop(errand, &*ends, place.at,
# The end is told to go on for another errand, not the one that heard of its rest.
rv_usb ¦ stick-end-goes-on-another ¦     stick_drop(errand, &*ends, place.at, ¦     let _another = stick_new(hw, &*ends);⏎    stick_bell(ends, hw, REST_OUT);⏎    stick_drop(errand, &*ends, place.at,
# An end is told to go on after the controller let go of the disk, and before the slot counts as free.
rv_usb ¦ stick-end-goes-on-late ¦         stick_clear(line, &*errand, &*ends);⏎ ¦         stick_bell(ends, hw, REST_IN);⏎        stick_clear(line, &*errand, &*ends);⏎
# The end inward is told to go on while the one outward is stopped.
rv_usb ¦ stick-end-goes-on-between ¦ REST_IN, since) && rests( ¦ REST_IN, since) && {⏎        stick_bell(ends, hw, REST_IN);⏎        true⏎    } && rests(
# What a disk says of whether it keeps what is written is believed though not all of its answer came.
rv_usb ¦ stick-cache-cut ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got > long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, of any page.
rv_usb ¦ stick-cache-any-page ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code / 64 % 2 != 0 || size < 10 {
# The same, of a page of the other form, where other bytes say how long it is (the review's).
rv_usb ¦ stick-cache-sub-page ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || size < 10 {
# The same, of a page that has nothing (the review's).
rv_usb ¦ stick-cache-empty-page ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 {
# The same, of a page that is longer than the answer.
rv_usb ¦ stick-cache-page-past ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 > skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, though after the page there is more, such as another that says something else (the review's).
rv_usb ¦ stick-cache-more-pages ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 < skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, though more came than the answer says that it has.
rv_usb ¦ stick-cache-more-came ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came < long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, though only the disk says that no more came, and not the controller (the review's).
rv_usb ¦ stick-cache-rest-hides ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, though what is before the page is not a whole block descriptor.
rv_usb ¦ stick-cache-part-block ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# The same, though there is more than one before it.
rv_usb ¦ stick-cache-more-blocks ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || skip > 8 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 { ¦     if came != long + 1 || got != long + 1 || long + 1 != skip + size + 6 || skip % 8 != 0 || code % 64 != 8 || code / 64 % 2 != 0 || size < 10 {
# Another bit of the page is taken for the one that says it.
rv_usb ¦ stick-cache-other-bit ¦     if flags / 4 % 2 == 1 { YES } else { NO } ¦     if flags / 2 % 2 == 1 { YES } else { NO }
# Yes is taken for no.
rv_usb ¦ stick-cache-turned ¦     if flags / 4 % 2 == 1 { YES } else { NO } ¦     if flags / 4 % 2 == 1 { NO } else { YES }
# Outside the proofs: an end that is at rest is told to go on at the right place with the mark that is not due there (what the rings hold is not
# part of the machine's state; the review's).
~rv_usb ¦ x-stick-place-other-mark ¦         let next = place_now(hw, device, ring); ¦         let now = place_now(hw, device, ring);⏎        let next = Place { at: now.at, mark: 1 - now.mark };
# Outside the proofs: all that was asked for counts as given of what a disk says of its cache (the same; tools/volumes-odd.py --cut-page sees it).
~rv_usb ¦ x-stick-cache-all ¦ caches(came(hw, device, 192), got(hw, device, 192),  ¦ caches(192, 192, 
# Outside the proofs: how much came of what a disk says of its cache is taken from what the disk says (the same; tools/volumes-odd.py
# --hidden-page sees it).
~rv_usb ¦ x-stick-cache-rest ¦ caches(came(hw, device, 192), got(hw, device, 192),  ¦ caches(got(hw, device, 192), got(hw, device, 192), 
# Outside the proofs: a sector that did not come, or not all of it, is taken for zeros (the same; --short sees it).
~rv_usb ¦ x-stick-short-sector ¦             if got(hw, device, count * 512) == count * 512 {⏎                return true;⏎            } ¦             return true;
# Outside the proofs: after one disk's request made ratvisor give the controller up, the next disk's is looked at (the same).
~rv_usb ¦ x-usb-poll-goes-on ¦     while device < MOST && hw_word_get(hw, STATE) == WORKS {⏎        if get(hw, device, KIND) == DISK { ¦     while device < MOST {⏎        if get(hw, device, KIND) == DISK {
# Outside the proofs: a request is started on a controller that was given up (the same).
~rv_usb ¦ x-usb-start-dead ¦     if slot >= MACHINE_SLOTS || hw_word_get(hw, STATE) != WORKS { ¦     if slot >= MACHINE_SLOTS {
# Outside the proofs: an entry is put in a ring of a controller that was given up (the same; tools/usb-dead.py sees it).
~rv_usb ¦ x-usb-push-dead ¦     if hw_word_get(hw, STATE) != WORKS {⏎        return;⏎    }⏎    let now = hw_word_get(hw, ring_word(device, which)) % 512;⏎    let n = now % 256 % 255;⏎    let mark = now / 256;⏎    let at = ring(device, which);⏎    board_put(board, hw, at + n * 16, first); ¦     let now = hw_word_get(hw, ring_word(device, which)) % 512;⏎    let n = now % 256 % 255;⏎    let mark = now / 256;⏎    let at = ring(device, which);⏎    board_put(board, hw, at + n * 16, first);
# Outside the proofs: and it is told that there is something new (the same).
~rv_usb ¦ x-usb-tell-dead ¦     if hw_word_get(hw, STATE) == WORKS {⏎        stick_other(bells, hw, device, end);⏎    } ¦     stick_other(bells, hw, device, end);
# Outside the proofs: the controller is reset though it does not say that it stopped (the same; tools/usb-dead.py sees it).
~rv_usb ¦ x-usb-halt-resets ¦     if !stands(hw) {⏎        hw_word_put(hw, RUNS_ON, 1);⏎        return false;⏎    }⏎    hw_word_put(hw, RUNS_ON, 0);⏎ ¦     hw_word_put(hw, RUNS_ON, if stands(hw) { 0 } else { 1 });⏎
# Outside the proofs: a register of a controller that was given up is written (the same; tools/usb-dead.py sees it).
~rv_usb ¦ x-usb-set-dead ¦     if hw_word_get(hw, STATE) == WORKS {⏎        set_always(hw, at, value);⏎    } ¦     set_always(hw, at, value);
# Outside the proofs: a disk is set up anew though the controller was given up when it was to let go of it (the same; `set` then writes nothing, but
# it is waited for).
~rv_usb ¦ x-usb-renew-dead ¦     gone(hw, board, on, parent, port);⏎    if hw_word_get(hw, STATE) != WORKS {⏎        return;⏎    }⏎ ¦     gone(hw, board, on, parent, port);⏎
# Outside the proofs: a request that failed too often ends though the controller did not let go of its disk (the same).
~rv_usb ¦ x-usb-settle-frees ¦                 renew(hw, &mut slots.board, &mut slots.on, device);⏎                if times < 3 { ¦                 if times < 3 {⏎                    renew(hw, &mut slots.board, &mut slots.on, device);
# Outside the proofs: the controller goes on with what it was given for a disk that does not answer (the same).
~rv_usb ¦ x-usb-restart-old ¦     let inward = unstall(hw, board, device, INWARD, answers);⏎ ¦     if !answers {⏎        return false;⏎    }⏎    let inward = unstall(hw, board, device, INWARD, answers);⏎
# `vm create` gives the root drive to machine 0, not to the new one.
rv_shell ¦ root-to-another ¦     give(disks, hw, machine as u64, to, root * 2048); ¦     give(disks, hw, 0, to, root * 2048);
# `vm create` makes the root drive and does not give it to the machine.
rv_shell ¦ root-not-given ¦     give(disks, hw, machine as u64, to, root * 2048);⏎ ¦
# The root drive has as many sectors as were MiB asked for.
rv_shell ¦ root-short ¦ make_named(&mut disks.volumes, hw, &mut disks.slots, to, root * 2048, lo, hi); ¦ make_named(&mut disks.volumes, hw, &mut disks.slots, to, root, lo, hi);
# The machine finds a larger drive than its volume is.
rv_shell ¦ root-told-larger ¦     give(disks, hw, machine as u64, to, root * 2048); ¦     give(disks, hw, machine as u64, to, root * 2048 + 1);
# The new machine stays though there is no root drive for it.
rv_shell ¦ root-half ¦         remove(vms, machine);⏎ ¦
# `vm create` with a root drive changes memory and processors.
rv_shell ¦ root-swapped ¦     let machine = add(hw, vms, size, vcpus, lo, hi); ¦     let machine = add(hw, vms, vcpus, size, lo, hi);
# A size that was typed for the root drive is not used.
rv_shell ¦ root-size-ignored ¦ let root = if argc == 4 { fourth } else ¦ let root = if argc == 4 && fourth == 0 { 0 } else
# `vm create NAME MIB VCPUS 0` makes a root drive all the same.
rv_shell ¦ root-anyway ¦ let root = if argc == 4 { fourth } else ¦ let root = if argc == 4 && fourth != 0 { fourth } else
# `vm create` with a root drive says that it is done, and does nothing.
rv_shell ¦ root-not-called ¦             shell.told = create_with_root(hw, &mut shell.vms, disks, second + second % 2, third, root, argc == 4, lo, hi); ¦             shell.told = DONE;
# A root drive that is larger than a volume can be is asked for.
rv_shell ¦ root-too-large ¦         if argc == 4 && fourth > 16384 { ¦         if argc == 4 && fourth > 16385 {
# `vm start` looks at another volume than the machine's, one that can be there (the review's).
rv_shell ¦ start-looks-elsewhere ¦         let vol = disks.of[slot] - 1;⏎        let what ¦         let vol = disks.of[slot] % 128;⏎        let what
# `vm start` goes on though the drive did not say what the volume has.
rv_shell ¦ start-unsaid-goes-on ¦         if what == UNSAID || what == EMPTY { ¦         if what == EMPTY {
# That the drive did not say it is told as a volume that has something else.
rv_shell ¦ start-unsaid-hidden ¦     let outcome = fetch_sectors(&mut disks.volumes, hw, &mut disks.slots, vol, 0, 1, 0);⏎    if !matches!(outcome, Outcome::Done) {⏎        return UNSAID; ¦     let outcome = fetch_sectors(&mut disks.volumes, hw, &mut disks.slots, vol, 0, 1, 0);⏎    if !matches!(outcome, Outcome::Done) {⏎        return ANOTHER;
# The table takes the first sector's place in the words, so that what was read of the volume's start is gone.
rv_shell ¦ start-table-over-first ¦ disks.slots, vol, 1, 33, 1); ¦ disks.slots, vol, 1, 33, 0);
# A volume without a sector counts as read.
rv_shell ¦ start-empty-goes-on ¦     if size == 0 {⏎        return EMPTY; ¦     if size == 0 {⏎        return ANOTHER;
# The volume's second sector is taken for its first.
rv_shell ¦ start-looks-past ¦ disks.slots, vol, 0, 1, 0); ¦ disks.slots, vol, 1, 1, 0);
# `vm create NAME MIB VCPUS 0` says that it is done, and makes no machine (the review's).
rv_shell ¦ create-none-not-made ¦         if root != 0 {⏎            shell.told = create_with_root( ¦         if argc == 4 && fourth == 0 {⏎            shell.told = DONE;⏎            return NEXT_KEY;⏎        }⏎        if root != 0 {⏎            shell.told = create_with_root(
# `vm create` without a root drive says that it failed, and the machine is there.
rv_shell ¦ create-failure-half ¦         shell.told = if number >= MAX_VMS { FAILED } else { DONE }; ¦         shell.told = if number >= MAX_VMS { FAILED } else { DONE };⏎        shell.told = FAILED;
# ---- Grouped shell command refusal, arity, and help-preservation controls ----
# `system report` resets the machine instead of showing the report.
rv_shell ¦ shell-report-reboots ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        return RESET;⏎    }
# Bare-group help closes port forwarding for machine 0.
rv_shell ¦ shell-bare-group-closes-ways ¦     if no_verb {⏎        show_help(hw, group);⏎        return NEXT_KEY;⏎    } ¦     if no_verb {⏎        close(&mut shell.ways, 0);⏎        show_help(hw, group);⏎        return NEXT_KEY;⏎    }
# `vm stop` accepts an extra argument.
rv_shell ¦ shell-stop-extra-arg ¦     if argc < cmd_min_args(cmd) || argc > cmd_max_args(cmd) {⏎        shell.told = NOT_SO; ¦     if argc < cmd_min_args(cmd) || (argc > cmd_max_args(cmd) && !(cmd == CMD_VM_STOP && argc == 2)) {⏎        shell.told = NOT_SO;
# `vm start` accepts an extra argument.
rv_shell ¦ shell-start-extra-arg ¦     if argc < cmd_min_args(cmd) || argc > cmd_max_args(cmd) {⏎        shell.told = NOT_SO; ¦     if argc < cmd_min_args(cmd) || (argc > cmd_max_args(cmd) && !(cmd == CMD_VM_START && argc == 2)) {⏎        shell.told = NOT_SO;
# Superseded flat `create` still makes a machine.
rv_shell ¦ shell-flat-create ¦     if group == GRP_NONE {⏎        put_text(hw, b"unknown command, or not its arguments: type help\r\n");⏎        return NEXT_KEY;⏎    } ¦     if group == GRP_NONE {⏎        if is_word(&shell.typed.bytes, start, end, b"create") {⏎            let _ = add(hw, &mut shell.vms, 512, 1, 97, 0);⏎            return NEXT_KEY;⏎        }⏎        put_text(hw, b"unknown command, or not its arguments: type help\r\n");⏎        return NEXT_KEY;⏎    }
# `net` is routed to `volume_command`, so `net format anyway` wipes volumes.
rv_shell ¦ shell-net-is-stor ¦     if group == GRP_STOR {⏎        shell.told = volume_command( ¦     if group == GRP_STOR || group == GRP_NET {⏎        shell.told = volume_command(
# `system usb` resets the machine.
rv_shell ¦ shell-usb-reboots ¦     if cmd == CMD_SYSTEM_USB {⏎        show_usb(hw);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_USB {⏎        return RESET;⏎    }
# Rejected `vm console` still redirects attachment to machine 0.
rv_shell ¦ shell-console-rejected-attaches ¦         shell.told = NOT_SO;⏎        if target >= 64 {⏎            tell_bad_vm(hw, target); ¦         shell.told = NOT_SO;⏎        shell.attached = 0;⏎        if target >= 64 {⏎            tell_bad_vm(hw, target);
# ---- Machine and volume names in the shell (ratvisor#10 part B + part A follow-ups) ----
# `create` does not store the machine's name.
rv_shell ¦ name-not-stored ¦     vms.base[slot] = place;⏎    vms.size[slot] = size;⏎    vms.vcpus[slot] = vcpus;⏎    vms.name_lo[slot] = lo;⏎    vms.name_hi[slot] = hi; ¦     vms.base[slot] = place;⏎    vms.size[slot] = size;⏎    vms.vcpus[slot] = vcpus;⏎    vms.name_lo[slot] = 0;⏎    vms.name_hi[slot] = 0;
# `create` accepts a duplicate machine name.
rv_shell ¦ name-duplicate-vm ¦ if vcpus == 0 || vcpus > MOST_VCPUS || !is_valid_name(lo, hi) || find_vm(vms, lo, hi) < MAX_VMS { ¦ if vcpus == 0 || vcpus > MOST_VCPUS || !is_valid_name(lo, hi) || find_vm(vms, 0, 0) < MAX_VMS {
# `vm create` reports a duplicate machine name as a failure (`FAILED`) instead of a refusal (`NOT_SO`).
rv_shell ¦ name-create-dup-fails ¦         if find_vm(&shell.vms, lo, hi) < MAX_VMS {⏎            put_text(hw, b"not created: a virtual machine with that name already exists\r\n");⏎            shell.told = NOT_SO; ¦         if find_vm(&shell.vms, lo, hi) < MAX_VMS {⏎            put_text(hw, b"not created: a virtual machine with that name already exists\r\n");⏎            shell.told = FAILED;
# `parse_new_name` accepts an uppercase letter as a valid name.
rv_shell ¦ name-malformed-upper ¦     if kind == WORD_NAME && valid {⏎        return NAME_OK;⏎    } ¦     if (kind == WORD_NAME && valid) || (start < end && bytes[start] >= 65 && bytes[start] <= 90) {⏎        return NAME_OK;⏎    }
# `pack_name` truncates names longer than 15 bytes instead of rejecting them.
rv_shell ¦ name-malformed-long ¦     if n > 15 {⏎        *lo = 1;⏎        *hi = 0;⏎        return;⏎    } ¦     let n = if n > 15 { 15 } else { n };
# `parse_new_name` accepts a digit-first word as a valid new name.
rv_shell ¦ name-malformed-digit ¦     if kind == WORD_NUM {⏎        return NAME_IS_NUM;⏎    } ¦     if kind == WORD_NUM {⏎        *lo = 97;⏎        *hi = 0;⏎        return NAME_OK;⏎    }
# `classify_word` treats boundary bytes outside `a..=z` as a name.
rv_shell ¦ name-classify-boundary ¦     } else if b >= 97 && b <= 122 {⏎        WORD_NAME ¦     } else if b >= 96 && b <= 122 {⏎        WORD_NAME
# `find_vm` checks only the first half of the machine's name.
rv_shell ¦ name-find-vm-ignores-hi ¦ if vms.state[i] != ABSENT && vms.name_lo[i] == lo && vms.name_hi[i] == hi { ¦ if vms.state[i] != ABSENT && vms.name_lo[i] == lo {
# `resolve_vm` returns the next machine slot on a name match.
rv_shell ¦ name-resolve-vm-next ¦         let k = find_vm(vms, lo, hi);⏎        if k < MAX_VMS { k as u64 } else { VM_NO_NAME } ¦         let k = find_vm(vms, lo, hi);⏎        if k < MAX_VMS { ((k + 1) % MAX_VMS) as u64 } else { VM_NO_NAME }
# `resolve_vm` treats any name word as machine 0.
rv_shell ¦ name-word-as-zero ¦         let k = find_vm(vms, lo, hi);⏎        if k < MAX_VMS { k as u64 } else { VM_NO_NAME } ¦         let _ = find_vm(vms, lo, hi);⏎        0
# `remove` leaves the deleted machine's name in place.
rv_shell ¦ name-not-cleared-delete ¦     vms.name_lo[number] = 0;⏎    vms.name_hi[number] = 0; ¦     let _ = number;
# `clone_vm` creates the cloned machine with a different valid name than `NEW`.
rv_shell ¦ name-clone-wrong-vm-name ¦     let new = add(hw, vms, vms.size[number as usize], vms.vcpus[number as usize], lo, hi); ¦     let wrong_lo: u64 = if lo % 256 == 97 { 98 } else { 97 };⏎    let new = add(hw, vms, vms.size[number as usize], vms.vcpus[number as usize], wrong_lo, 0);
# `clone_vm` creates the cloned volume without a name.
rv_shell ¦ name-clone-vol-nameless ¦     let outcome = copy_named(&mut disks.volumes, hw, &mut disks.slots, from, to, lo, hi); ¦     let outcome = copy_named(&mut disks.volumes, hw, &mut disks.slots, from, to, 0, 0);
# `vm clone` swaps the source VM and new name arguments.
rv_shell ¦ name-clone-swap-args ¦         let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        let ns = parse_new_name(&shell.typed.bytes, start3, end3, &mut lo, &mut hi);⏎        if ns != NAME_OK {⏎            tell_bad_new_name(hw, ns);⏎            shell.told = NOT_SO;⏎            return NEXT_KEY;⏎        }⏎        let target = resolve_vm(&shell.vms, &shell.typed.bytes, start2, end2); ¦         let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        let ns = parse_new_name(&shell.typed.bytes, start2, end2, &mut lo, &mut hi);⏎        if ns != NAME_OK {⏎            tell_bad_new_name(hw, ns);⏎            shell.told = NOT_SO;⏎            return NEXT_KEY;⏎        }⏎        let target = resolve_vm(&shell.vms, &shell.typed.bytes, start3, end3);
# `create_with_root` names the root volume with a different valid name than `NAME`.
rv_shell ¦ name-root-vol-wrong ¦     let outcome = make_named(&mut disks.volumes, hw, &mut disks.slots, to, root * 2048, lo, hi); ¦     let wrong_lo: u64 = if lo % 256 == 97 { 98 } else { 97 };⏎    let outcome = make_named(&mut disks.volumes, hw, &mut disks.slots, to, root * 2048, wrong_lo, 0);
# `create_with_root` reuses an existing volume named `NAME` instead of refusing.
rv_shell ¦ name-root-reuses-existing ¦     if existing < VOLUMES {⏎        tell_name_taken( ¦     if existing < VOLUMES {⏎        let machine = add(hw, vms, size, vcpus, lo, hi);⏎        if machine < MAX_VMS {⏎            let _ = give_volume(disks, hw, machine as u64, existing);⏎            return DONE;⏎        }⏎        tell_name_taken(
# `resolve_vol` reports a lookup failure as "no volume with that name".
rv_shell ¦ name-lookup-fail-as-missing ¦     if !disks.volumes.usable {⏎        return VOL_FAILED;⏎    } ¦     if !disks.volumes.usable {⏎        return VOL_NO_NAME;⏎    }
# `stor delete` resolves a volume name in the machine table instead of the volume store.
rv_shell ¦ name-vol-looks-in-vms ¦     if cmd == CMD_STOR_DELETE {⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1); ¦     if cmd == CMD_STOR_DELETE {⏎        let vol = resolve_vm(vms, bytes, start1, end1);
# `net forward` lets an unresolved sentinel (`VM_NO_NAME`, 60 mod 64) forward to slot 60 without going out of bounds.
rv_shell ¦ name-forward-sentinel ¦     if cmd == CMD_NET_FORWARD {⏎        let target = resolve_vm(&shell.vms, &shell.typed.bytes, start3, end3);⏎        if target >= 64 {⏎            shell.told = NOT_SO;⏎            tell_bad_vm(hw, target);⏎        } else if shell.vms.state[target as usize] == ABSENT { ¦     if cmd == CMD_NET_FORWARD {⏎        let target = resolve_vm(&shell.vms, &shell.typed.bytes, start3, end3);⏎        if target >= 64 {⏎            shell.told = NOT_SO;⏎            let _ = forward(&mut shell.ways, first, target % 64, third);⏎            tell_bad_vm(hw, target);⏎        } else if shell.vms.state[target as usize] == ABSENT {
# `net forward` forwards to VM 1 port 22 when target is 0 and guest port is 65558 (the port's carry goes into the machine's field).
rv_shell ¦ name-forward-port-carry ¦         } else if third == 0 || !forward(&mut shell.ways, first, target, third) { ¦         } else if third == 0 || !forward(&mut shell.ways, first, (target + third / 65536) % 64, third % 65536) {
# `list_volumes` reports DONE when reading a volume's name fails on the drive.
rv_shell ¦ name-list-name-fail-done ¦             if !name_of(&mut disks.volumes, hw, &mut disks.slots, vol, &mut lo, &mut hi) {⏎                return tell_outcome(hw, &Outcome::Failed, b"");⏎            } ¦             if !name_of(&mut disks.volumes, hw, &mut disks.slots, vol, &mut lo, &mut hi) {⏎                return DONE;⏎            }
# `stor info` reads and reports metadata for the next volume instead of the resolved volume.
rv_shell ¦ name-info-next-vol ¦     if cmd == CMD_STOR_INFO {⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1);⏎        if vol >= VOLUMES {⏎            return tell_bad_vol(hw, vol);⏎        }⏎        let sectors = size_of(&mut disks.volumes, hw, &mut disks.slots, vol);⏎        if !disks.volumes.usable {⏎            return tell_outcome(hw, &Outcome::Failed, b"");⏎        }⏎        if sectors == NO_VOLUME {⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        if !name_of(&mut disks.volumes, hw, &mut disks.slots, vol, &mut lo, &mut hi) {⏎            if !disks.volumes.usable {⏎                return tell_outcome(hw, &Outcome::Failed, b"");⏎            }⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        report_volume(hw, vms, disks, info, vol, lo, hi, sectors); ¦     if cmd == CMD_STOR_INFO {⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1);⏎        if vol >= VOLUMES {⏎            return tell_bad_vol(hw, vol);⏎        }⏎        let other = (vol + 1) % VOLUMES;⏎        let sectors = size_of(&mut disks.volumes, hw, &mut disks.slots, other);⏎        if !disks.volumes.usable {⏎            return tell_outcome(hw, &Outcome::Failed, b"");⏎        }⏎        if sectors == NO_VOLUME {⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        if !name_of(&mut disks.volumes, hw, &mut disks.slots, other, &mut lo, &mut hi) {⏎            if !disks.volumes.usable {⏎                return tell_outcome(hw, &Outcome::Failed, b"");⏎            }⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        report_volume(hw, vms, disks, info, other, lo, hi, sectors);
# `stor info` reports metadata from the next volume while establishing existence of the requested volume via `show_sector`.
rv_shell ¦ name-info-next-vol-show-sector ¦     if cmd == CMD_STOR_INFO {⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1);⏎        if vol >= VOLUMES {⏎            return tell_bad_vol(hw, vol);⏎        }⏎        let sectors = size_of(&mut disks.volumes, hw, &mut disks.slots, vol);⏎        if !disks.volumes.usable {⏎            return tell_outcome(hw, &Outcome::Failed, b"");⏎        }⏎        if sectors == NO_VOLUME {⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        if !name_of(&mut disks.volumes, hw, &mut disks.slots, vol, &mut lo, &mut hi) {⏎            if !disks.volumes.usable {⏎                return tell_outcome(hw, &Outcome::Failed, b"");⏎            }⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        report_volume(hw, vms, disks, info, vol, lo, hi, sectors);⏎        return DONE; ¦     if cmd == CMD_STOR_INFO {⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1);⏎        if vol >= VOLUMES {⏎            return tell_bad_vol(hw, vol);⏎        }⏎        let other = (vol + 1) % VOLUMES;⏎        let sectors = size_of(&mut disks.volumes, hw, &mut disks.slots, other);⏎        if !disks.volumes.usable {⏎            return tell_outcome(hw, &Outcome::Failed, b"");⏎        }⏎        if sectors == NO_VOLUME {⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        let mut lo: u64 = 0;⏎        let mut hi: u64 = 0;⏎        if !name_of(&mut disks.volumes, hw, &mut disks.slots, other, &mut lo, &mut hi) {⏎            if !disks.volumes.usable {⏎                return tell_outcome(hw, &Outcome::Failed, b"");⏎            }⏎            put_text(hw, b"there is no volume with that number\r\n");⏎            return NOT_SO;⏎        }⏎        report_volume(hw, vms, disks, info, other, lo, hi, sectors);⏎        return show_sector(hw, disks, vol, 0);
# `vm delete` erases the deleted machine's retained volume.
rv_shell ¦ name-delete-erases-vol ¦             take_volume(disks, hw, target);⏎            say_left(hw, disks, had); ¦             take_volume(disks, hw, target);⏎            if had != 0 { let _ = erase(disks, hw, had - 1); }⏎            say_left(hw, disks, had);
# `stor attach` attaches the next volume instead of the resolved one.
rv_shell ¦ name-attach-wrong-vol ¦         let outcome = give_volume(disks, hw, vm, vol); ¦         let outcome = give_volume(disks, hw, vm, (vol + 1) % VOLUMES);
# `stor attach` swaps the volume and VM arguments.
rv_shell ¦ name-attach-swap-args ¦         let vm = resolve_vm(vms, bytes, start2, end2);⏎        if vm >= 64 {⏎            tell_bad_vm(hw, vm);⏎            return NOT_SO;⏎        }⏎        if vms.state[vm as usize] != STOPPED {⏎            tell_not_stopped(hw);⏎            return NOT_SO;⏎        }⏎        let vol = resolve_vol(disks, hw, bytes, start1, end1); ¦         let vm = resolve_vm(vms, bytes, start1, end1);⏎        if vm >= 64 {⏎            tell_bad_vm(hw, vm);⏎            return NOT_SO;⏎        }⏎        if vms.state[vm as usize] != STOPPED {⏎            tell_not_stopped(hw);⏎            return NOT_SO;⏎        }⏎        let vol = resolve_vol(disks, hw, bytes, start2, end2);
# `stor detach` detaches the next machine instead of the resolved one.
rv_shell ¦ name-detach-wrong-vm ¦         take_volume(disks, hw, vm);⏎        put_text(hw, b"detached\r\n"); ¦         take_volume(disks, hw, (vm + 1) % 64);⏎        put_text(hw, b"detached\r\n");
# `stor write` writes to the next volume instead of the resolved one.
rv_shell ¦ name-write-wrong-vol ¦         let told = write_sector(hw, disks, vol, second, bytes, start3, len); ¦         let told = write_sector(hw, disks, (vol + 1) % VOLUMES, second, bytes, start3, len);
# `stor write` writes to sector 0 instead of the typed sector.
rv_shell ¦ name-write-wrong-sector ¦         let told = write_sector(hw, disks, vol, second, bytes, start3, len); ¦         let told = write_sector(hw, disks, vol, 0, bytes, start3, len);
# `stor create` creates the volume with a different valid name than `NAME`.
rv_shell ¦ shell-stor-create-wrong-name ¦         let outcome = make_named(&mut disks.volumes, hw, &mut disks.slots, vol, second * 2048, lo, hi); ¦         let wrong_lo: u64 = if lo % 256 == 97 { 98 } else { 97 };⏎        let outcome = make_named(&mut disks.volumes, hw, &mut disks.slots, vol, second * 2048, wrong_lo, 0);
# ---- System report command (ratvisor#11) ----
# `collect_report_stats` excludes stopped machines from allocated memory.
rv_shell ¦ report-stopped-excluded ¦             allocated += taken(vms, i); ¦             allocated += taken(vms, i) * (vms.state[i] as u64 / 2);
# `collect_report_stats` counts absent slots as present machines.
rv_shell ¦ report-absent-counted ¦             if vms.state[i] == RUNNING {⏎                running += 1;⏎            } else {⏎                stopped += 1;⏎            }⏎        } ¦             if vms.state[i] == RUNNING {⏎                running += 1;⏎            } else {⏎                stopped += 1;⏎            }⏎        } else {⏎            present += 1;⏎        }
# `collect_report_stats` omits slot 63 when aggregating machines and attachments.
rv_shell ¦ report-omits-slot-63 ¦     let mut attached: u64 = 0;⏎    let mut i: usize = 0;⏎    while i < MAX_VMS { ¦     let mut attached: u64 = 0;⏎    let mut i: usize = 0;⏎    while i < MAX_VMS - 1 {
# `collect_report_stats` swaps running and stopped machine counts.
rv_shell ¦ report-swaps-running-stopped ¦             if vms.state[i] == RUNNING {⏎                running += 1;⏎            } else {⏎                stopped += 1;⏎            } ¦             if vms.state[i] == RUNNING {⏎                stopped += 1;⏎            } else {⏎                running += 1;⏎            }
# `collect_report_stats` reports the whole pool as free memory instead of subtracting allocated memory.
rv_shell ¦ report-total-as-free ¦         free_mib: vms.pool_size - allocated, ¦         free_mib: vms.pool_size,
# `collect_report_stats` counts unattached slots instead of attached volumes.
rv_shell ¦ report-attach-miscount ¦         if disks.of[i] != 0 {⏎            attached += 1;⏎        } ¦         if disks.of[i] != 0 {⏎            attached += 0;⏎        } else {⏎            attached += 1;⏎        }
# `collect_report_stats` reports total chunks as free chunks when the store is usable.
rv_shell ¦ report-wrong-free-chunks ¦         store_free_chunks, ¦         store_free_chunks: store_chunks,
# `collect_report_stats` divides free chunks by 2 instead of 4 for free MiB.
rv_shell ¦ report-wrong-free-mib ¦     let store_free_mib = store_free_chunks / 4; ¦     let store_free_mib = store_free_chunks / 2;
# `collect_report_stats` exposes total chunks even when the volume store is unusable.
rv_shell ¦ report-unusable-leaks-chunks ¦         store_chunks, ¦         store_chunks: disks.volumes.chunks,
# `system report` stops machine 0.
rv_shell ¦ report-stops-vm0 ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        let _ = stop_vm(hw, &mut shell.vms, 0);⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `system report` clears port forwarding for machine 0.
rv_shell ¦ report-clears-ways ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        close(&mut shell.ways, 0);⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `system report` detaches machine 0's volume.
rv_shell ¦ report-changes-attach ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        take_volume(disks, hw, 0);⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `system report` with an extra argument clears port forwarding for machine 0 instead of refusing cleanly.
rv_shell ¦ report-extra-arg-mutates ¦     if argc < cmd_min_args(cmd) || argc > cmd_max_args(cmd) {⏎        shell.told = NOT_SO;⏎        show_usage(hw, cmd);⏎        return NEXT_KEY;⏎    } ¦     if argc < cmd_min_args(cmd) || argc > cmd_max_args(cmd) {⏎        if cmd == CMD_SYSTEM_REPORT {⏎            close(&mut shell.ways, 0);⏎        }⏎        shell.told = NOT_SO;⏎        show_usage(hw, cmd);⏎        return NEXT_KEY;⏎    }
# `system report` sets shell.told to DONE instead of OTHER.
rv_shell ¦ report-told-done ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        shell.told = DONE;⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `system report` calls `volumes_ready` before rendering (violating `disks.new == disks.old`).
rv_shell ¦ report-calls-volumes-ready ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        let _ = volumes_ready(hw, disks);⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `collect_report_stats` takes `pool_mib` from `pool_base` instead of `pool_size`.
rv_shell ¦ report-pool-from-base ¦         pool_mib: vms.pool_size, ¦         pool_mib: vms.pool_base,
# `collect_report_stats` trusts cached `usable` before checking USB physical availability/revalidation.
rv_shell ¦ report-usb-unplug-ready ¦     } else if on_usb && !usb_present {⏎        STORE_USB_NOT_READY⏎    } else if on_usb && !usb_ready {⏎        STORE_NOT_LOADED⏎    } else if store_usable {⏎        STORE_READY ¦     } else if store_usable {⏎        STORE_READY⏎    } else if on_usb && !usb_present {⏎        STORE_USB_NOT_READY⏎    } else if on_usb && !usb_ready {⏎        STORE_NOT_LOADED
# `system report` discards network connection ownership (`shell.owners`).
rv_shell ¦ report-clears-lease ¦     if cmd == CMD_SYSTEM_REPORT {⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    } ¦     if cmd == CMD_SYSTEM_REPORT {⏎        shell.lease = no_lease();⏎        show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        return NEXT_KEY;⏎    }
# `show_report` corrupts `stats.free_mib` between `collect_report_stats` and `render_report`.
rv_shell ¦ report-corrupts-stats-before-render ¦     let stats = collect_report_stats(vms, disks, has_area, driven, on_usb, usb_other, usb_present, usb_ready);⏎    render_report(hw, vms, ways, wires, lease, disks, has_area, driven, on_usb, usb_other, usb_present, usb_ready, &stats, job); ¦     let mut stats = collect_report_stats(vms, disks, has_area, driven, on_usb, usb_other, usb_present, usb_ready);⏎    stats.free_mib = stats.pool_mib;⏎    render_report(hw, vms, ways, wires, lease, disks, has_area, driven, on_usb, usb_other, usb_present, usb_ready, &stats, job);
# `collect_report_stats` always marks the volume store as usable.
rv_shell ¦ report-store-always-usable ¦         store_usable, ¦         store_usable: true,
# ---- Shell Tab completion (ratvisor#7) ----
# Tab also runs `obey` on the prompt line.
rv_shell ¦ tab-obeys ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed); ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);⏎        let _ = obey(hw, layout, shell, disks, fours, sixes);
# `complete` overwrites from one byte before `len` instead of keeping the typed prefix.
rv_shell ¦ tab-drops-byte ¦             while j < ext {⏎                typed.bytes[len + j] = first.bytes[cur_len + j];⏎                j += 1;⏎            }⏎            typed.len = len + ext;⏎            if typed.len < LINE { ¦             let base = if len > 0 { len - 1 } else { 0 };⏎            while j < ext {⏎                typed.bytes[base + j] = first.bytes[cur_len + j];⏎                j += 1;⏎            }⏎            typed.len = len + ext;⏎            if typed.len < LINE {
# `complete` drops the `len + ext <= LINE` room check on a unique match.
rv_shell ¦ tab-overflows ¦     if matches == 1 {⏎        let ext = first.len - cur_len;⏎        if len + ext <= LINE { ¦     if matches == 1 {⏎        let ext = first.len - cur_len;⏎        if len + ext <= LINE + 16 {
# `complete` completes to the first candidate when several candidates match.
rv_shell ¦ tab-first-candidate ¦     let ext = lcp - cur_len;⏎    if ext > 0 { ¦     let ext = first.len - cur_len;⏎    if ext > 0 {
# `complete` appends a trailing space even when several candidates match.
rv_shell ¦ tab-space-when-ambiguous ¦             typed.len = len + ext;⏎        }⏎    } else {⏎        list_candidates(hw, vms, None, typed, cur_start, mode, group); ¦             typed.len = len + ext;⏎            if typed.len < LINE {⏎                typed.bytes[typed.len] = 32;⏎                typed.len += 1;⏎            }⏎        }⏎    } else {⏎        list_candidates(hw, vms, None, typed, cur_start, mode, group);
# `complete` halves the shared prefix extension instead of taking the full LCP.
rv_shell ¦ tab-short-lcp ¦     let ext = lcp - cur_len;⏎    if ext > 0 { ¦     let ext = (lcp - cur_len) / 2;⏎    if ext > 0 {
# `cand_at` offers verbs from any group instead of checking `cmd_group(id) == group`.
rv_shell ¦ tab-verb-any-group ¦         if cmd_group(id) == group {⏎            slice_cand(cmd_verb(id))⏎        } else {⏎            empty_cand()⏎        } ¦         if cmd_group(id) != GRP_NONE {⏎            slice_cand(cmd_verb(id))⏎        } else {⏎            empty_cand()⏎        }
# `cand_at` offers `help` after `help`.
rv_shell ¦ tab-help-help ¦     } else if mode == CAND_HELP_GROUPS && idx < GRP_COUNT - 1 {⏎        slice_cand(group_name(idx + 2)) ¦     } else if mode == CAND_HELP_GROUPS && idx < GRP_COUNT - 1 {⏎        slice_cand(group_name(idx + 1))
# `cand_at` includes absent machine slots as VM-name candidates.
rv_shell ¦ tab-absent-vm ¦     } else if mode == CAND_VMS && idx < MAX_VMS {⏎        if vms.state[idx] != ABSENT {⏎            name_cand(vms.name_lo[idx], vms.name_hi[idx]) ¦     } else if mode == CAND_VMS && idx < MAX_VMS {⏎        if vms.state[idx] == ABSENT || vms.state[idx] != ABSENT {⏎            name_cand(vms.name_lo[idx], vms.name_hi[idx])
# `cmd_arg_kind` treats `stor attach` argument 0 (`VOL`) as `ARG_VM`.
rv_shell ¦ tab-vm-at-vol ¦ || id == CMD_NET_UNPLUG || id == CMD_NET_PRIVATE) {⏎        ARG_VM ¦ || id == CMD_NET_UNPLUG || id == CMD_NET_PRIVATE || id == CMD_STOR_ATTACH) {⏎        ARG_VM
# `cand_matches` skips checking byte 0 of the prefix.
rv_shell ¦ tab-prefix-skips-first ¦     let mut i: usize = 0;⏎    while i < end - start {⏎        if bytes[start + i] != cand.bytes[i] { ¦     let mut i: usize = 1;⏎    while i < end - start {⏎        if bytes[start + i] != cand.bytes[i] {
# Tab resets `shell.past.at` to `shell.past.count`.
rv_shell ¦ tab-past-reset ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed); ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);⏎        shell.past.at = shell.past.count;
# Tab is handled before checking whether a VM console is attached.
rv_shell ¦ tab-in-console ¦     if shell.attached < NONE {⏎        if code == 29 || scan == F12 { ¦     if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);⏎        prompt(hw, shell);⏎        return NEXT_KEY;⏎    }⏎    if shell.attached < NONE {⏎        if code == 29 || scan == F12 {
# `take_key` dispatches Tab on code 11 instead of code 9, disabling Tab completion.
rv_shell ¦ tab-dispatch-wrong-key ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed); ¦     } else if code == 11 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);
# `take_key` clears the prompt buffer immediately after calling `complete`.
rv_shell ¦ tab-clears-after-complete ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);⏎    } else if code == 12 ¦     } else if code == 9 {⏎        tab(hw, &shell.vms, disks, &mut shell.typed);⏎        shell.typed.len = 0;⏎    } else if code == 12
# `complete` omits the trailing space when a unique completion reaches 95 bytes (off-by-one room check).
rv_shell ¦ tab-omits-last-space ¦             typed.len = len + ext;⏎            if typed.len < LINE {⏎                typed.bytes[typed.len] = 32; ¦             typed.len = len + ext;⏎            if typed.len + 1 < LINE {⏎                typed.bytes[typed.len] = 32;
# ---- Single-line help rows and whole-line serial output (ratvisor#12) ----
# `put_help_row` emits the description in a separate `put_text` call instead of one whole CRLF-terminated row.
rv_shell ¦ help-row-split-desc ¦     let row = format_help_row(group, verb, args, desc);⏎    put_text(hw, &row.bytes[..row.len]); ¦     let row = format_help_row(group, verb, args, desc);⏎    put_text(hw, &row.bytes[..row.len]);⏎    put_text(hw, desc);
# `put_help_row` writes padding spaces one `put_text(hw, b" ")` call at a time (old partial-line bug).
rv_shell ¦ help-row-pad-per-space ¦     let row = format_help_row(group, verb, args, desc);⏎    put_text(hw, &row.bytes[..row.len]); ¦     let row = format_help_row(group, verb, args, desc);⏎    put_text(hw, &row.bytes[..row.len]);⏎    put_text(hw, b" ");
# `tell_creation` writes `verb_not` and the reason in two separate `put_text` calls (splitting one diagnostic across two screen rows).
rv_shell ¦ tell-creation-split-prefix ¦         Creation::NameTaken => {⏎            put_prefixed(hw, verb_not, b": a volume with that name already exists"); ¦         Creation::NameTaken => {⏎            put_text(hw, verb_not);⏎            put_text(hw, b": a volume with that name already exists\r\n");
# `end_line` writes spaces instead of CRLF at the end of the line.
rv_shell ¦ end-line-drops-crlf ¦     line.bytes[at] = 13;⏎    line.bytes[at + 1] = 10; ¦     line.bytes[at] = 32;⏎    line.bytes[at + 1] = 32;
# `format_help_row` omits the trailing CRLF from the assembled row.
rv_shell ¦ help-row-drops-crlf ¦     bytes[col] = 13;⏎    bytes[col + 1] = 10;⏎    HelpRow { bytes, len: col + 2 } ¦     HelpRow { bytes, len: col }
# `format_help_row` pads to column 33 instead of `HELP_COL` (34).
rv_shell ¦ help-row-wrong-pad ¦     while col < HELP_COL {⏎        bytes[col] = 32;⏎        col += 1;⏎    } ¦     while col < HELP_COL - 1 {⏎        bytes[col] = 32;⏎        col += 1;⏎    }
# `cmd_desc` returns a description exceeding the 66-byte contractual bound.
rv_shell ¦ help-desc-too-long ¦     else if id == CMD_VM_CREATE { b"a new one, with this memory and these processors, and a root drive" } ¦     else if id == CMD_VM_CREATE { b"a new one, with this memory and these processors, and a root drive!" }
# ---- The screen's mode again, after its plug was out (ratvisor#14) ----
# The processors' cells are kept past the end of the shared text.
rv_screen ¦ screen-cells-past-text ¦ const CELLS: u64 = 608; ¦ const CELLS: u64 = 700;
# `progress` keeps a cell for processors that have none.
rv_screen ¦ screen-cell-any-processor ¦     if index >= 512 {⏎        return; ¦     if index >= 1024 {⏎        return;
# Ctrl-L is not the key that asks for the screen.
rv_shell ¦ screen-key-wrong ¦     } else if code == 12 {⏎ ¦     } else if code == 11 {⏎
# Ctrl-L throws away what was typed.
rv_shell ¦ screen-key-clears-line ¦         shell.screen = WANTED;⏎        return NEXT_KEY; ¦         shell.screen = WANTED;⏎        shell.typed.len = 0;⏎        return NEXT_KEY;
# Ctrl-L boots the next disk.
rv_shell ¦ screen-key-boots ¦         shell.screen = WANTED;⏎        return NEXT_KEY; ¦         shell.screen = WANTED;⏎        return BOOT;
# The screen is drawn anew with every key from then on.
rv_shell ¦ screen-drawn-for-ever ¦             shell.screen = SHOWN;⏎            screen_on(hw); ¦             shell.screen = ASKED;⏎            screen_on(hw);
# `asks_screen` asks while a machine's console is shown, over which the shell's would be drawn.
rv_shell ¦ screen-asked-in-console ¦     if shell.screen != WANTED || shell.attached < NONE { ¦     if shell.screen != WANTED {
# `asks_screen` asks again and again.
rv_shell ¦ screen-asked-for-ever ¦     shell.screen = ASKED;⏎    ASKS ¦     shell.screen = WANTED;⏎    ASKS
# `asks_screen` drops the wish without asking.
rv_shell ¦ screen-never-asked ¦     shell.screen = ASKED;⏎    ASKS ¦     shell.screen = ASKED;⏎    NOTHING
# Leaving a machine's console forgets that Ctrl-L was typed.
rv_shell ¦ screen-leave-forgets ¦     shell.attached = NONE;⏎    detach(hw); ¦     shell.attached = NONE;⏎    shell.screen = SHOWN;⏎    detach(hw);
# The firmware is told to set the mode without a note of it, so that nothing is drawn afterwards.
ratvisor ¦ main-screen-not-noted ¦             if request.kind == 0 && asks_screen(hw, shell) == ASKS { ¦             if request.kind == 0 {
# The firmware is told to set the mode whenever there is room for it, and the note of it is made up.
ratvisor ¦ main-screen-unwished ¦             if request.kind == 0 && asks_screen(hw, shell) == ASKS { ¦             if request.kind == 0 {⏎                shell.screen = 2;
# `handle` takes the letter a for Ctrl-L.
ratvisor ¦ main-key-a-for-screen ¦ take_key(hw, layout, shell, disks, fours, sixes, *typed, bit(regs.r8, 0)) ¦ take_key(hw, layout, shell, disks, fours, sixes, if *typed == 97 { 12 } else { *typed }, bit(regs.r8, 0))
# The shell takes the letter a for Ctrl-L.
rv_shell ¦ screen-key-a ¦     } else if code == 12 {⏎ ¦     } else if code == 12 || code == 97 {⏎
# `asks_screen` throws away what was typed.
rv_shell ¦ screen-ask-clears-line ¦     shell.screen = ASKED;⏎    ASKS ¦     shell.screen = ASKED;⏎    shell.typed.len = 0;⏎    ASKS
# `system report` has the screen's mode set again.
rv_shell ¦ screen-report-wants ¦         show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job); ¦         show_report(hw, &shell.vms, &shell.ways, &shell.wires, &shell.lease, disks, &shell.job);⏎        shell.screen = WANTED;
# `net status` does.
rv_shell ¦ screen-status-wants ¦         show_network(hw, &shell.wires, &shell.lease);⏎        return NEXT_KEY; ¦         show_network(hw, &shell.wires, &shell.lease);⏎        shell.screen = WANTED;⏎        return NEXT_KEY;
# What the firmware's side says of the screen is not heeded: it is taken to be there again.
rv_shell ¦ screen-good-unheeded ¦         if screen_good {⏎ ¦         if screen_good || key == 0 {⏎
# The mode was not set again, but the screen is taken to be as it should be.
rv_shell ¦ screen-lost-as-shown ¦             shell.screen = LOST; ¦             shell.screen = SHOWN;
# It is tried again and again without a key.
rv_shell ¦ screen-lost-as-wanted ¦             shell.screen = LOST; ¦             shell.screen = WANTED;
# `handle` heeds the wrong bit of what the firmware's side says of the screen.
ratvisor ¦ main-screen-wrong-bit ¦ sixes, *typed, bit(regs.r8, 0)) ¦ sixes, *typed, bit(regs.r8, 1))
# The mode was set again, but unless a key came with that, the screen stays dark.
rv_shell ¦ screen-good-needs-key ¦         if screen_good {⏎ ¦         if screen_good && key != 0 {⏎
# `handle` drops it so.
ratvisor ¦ main-good-needs-key ¦ sixes, *typed, bit(regs.r8, 0)) ¦ sixes, *typed, bit(regs.r8, 0) && *typed != 0)
# The firmware's side says that it set the mode again, or that it could not, and without a key that is passed over.
ratvisor ¦ main-idle-skips-renewal ¦         let answer = take_key(hw, layout, shell, disks, fours, sixes, *typed, bit(regs.r8, 0)); ¦         let answer = if *typed == 0 && shell.screen == 2 {⏎            NEXT_KEY⏎        } else {⏎            take_key(hw, layout, shell, disks, fours, sixes, *typed, bit(regs.r8, 0))⏎        };
# The same, passed over with the answer that gives the USB controller back.
ratvisor ¦ main-renewal-as-usb-back ¦         regs.rax = answer; ¦         regs.rax = if *typed == 0 && regs.r8 == 0 { USB_BACK } else { answer };
# A screen that failed is taken to be there again with the next call without a key.
ratvisor ¦ main-lost-forgotten ¦         regs.rax = answer; ¦         regs.rax = answer;⏎        if *typed == 0 && shell.screen == 3 {⏎            shell.screen = 0;⏎        }
# Without any key the firmware is asked to set the mode again, at once.
ratvisor ¦ main-idle-wishes ¦         *typed = input(hw, regs.rcx); ¦         *typed = input(hw, regs.rcx);⏎        if *typed == 0 && regs.rcx == 0 {⏎            shell.screen = 1;⏎        }
# Without any key the firmware is to be asked with the next call.
ratvisor ¦ main-idle-wishes-later ¦                 regs.rax = SCREEN;⏎            } ¦                 regs.rax = SCREEN;⏎            } else if *typed == 0 {⏎                shell.screen = 1;⏎            }
# The firmware's key is taken for Ctrl-L, whatever it is.
ratvisor ¦ main-input-screen ¦     if given == 0 { usb_key(hw) } else { given } ¦     if given == 0 { usb_key(hw) } else { 12 }
# A wish that could not be asked at once is dropped by the next call without a key.
rv_shell ¦ screen-wish-dropped ¦     if shell.screen == ASKED {⏎ ¦     if shell.screen == WANTED && key == 0 {⏎        shell.screen = SHOWN;⏎    }⏎    if shell.screen == ASKED {⏎
# `asks_screen` says that nothing is wished for when it is only too early to ask.
rv_shell ¦ screen-later-as-nothing ¦         return LATER; ¦         return NOTHING;
# Outside the proofs: `screen_off` does not wait for the processors that are in the middle of a character (what processors do to each other
# through the shared words is in no contract, and no test sees it: the moment is too short to hit).
~rv_screen ¦ x-screen-off-no-wait ¦         if hw_counted(hw, BEGUN) == ended { ¦         if hw_counted(hw, BEGUN) >= ended {
# Outside the proofs: what is drawn after `system boot`, when the mode is another, is drawn in the old shape (what the screen shows is in no
# contract, and no test sees it either: ratvisor says something then only if it stops the machine).
~ratvisor ¦ x-main-boot-not-dark ¦                 if bit(regs.r8, 1) { ¦                 if bit(regs.r8, 2) {
# Outside the proofs: ratvisor draws on while the mode is being set again, and if that failed (the same; tools/test-screen.py sees it).
~rv_shell ¦ x-screen-ask-not-dark ¦     if !screen_off(hw) {⏎        return LATER;⏎    }⏎ ¦
# Outside the proofs: `draw_char` draws on a screen that is off (the same).
~rv_screen ¦ x-screen-dark-unheeded ¦     if hw_word_get(hw, DARK) == 0 { ¦     if hw_word_get(hw, DARK) <= 1 {
# Outside the proofs: a machine's request to its disk is never done, as the firmware's side is told to come back at once in its place (what the answers mean
# to the stub is in no contract). The compiled test sees it (`asks the firmware for the disk`).
~ratvisor ¦ x-main-disk-unsaid ¦                 ask_firmware(regs, &request);⏎ ¦                 ask_firmware(regs, &request);⏎                regs.rax = AT_ONCE;⏎
# The firmware is not told whose request it is.
ratvisor ¦ copy-firmware-unnamed ¦ regs.rdx = request.kind % 4 + request.vm % 64 * 0x100; ¦ regs.rdx = request.kind % 4;
# The firmware is told to read where it was asked to write.
ratvisor ¦ hand-erase-handoff ¦                 ask_firmware(regs, &request);⏎ ¦                 ask_firmware(regs, &request);⏎                regs.rdx = request.kind % 4;⏎
# The same again, as said above the one before: firmware sector.
ratvisor ¦ hand-firmware-sector ¦                 ask_firmware(regs, &request);⏎ ¦                 ask_firmware(regs, &request);⏎                regs.r8 = 0;⏎
# The memory of the machines goes to the guest also when the shell asks for something else.
ratvisor ¦ pool-any-answer ¦             if answer == BOOT { ¦             if answer != AT_ONCE {
# A processor that is taken for a machine opens that memory to the guest, as if the shell had closed.
ratvisor ¦ pool-when-taken ¦     if stop == LEFT { ¦     if stop >= LEFT {
# Outside the proofs: nothing is drawn after the mode was set again (what the screen shows is in no contract; tools/test-screen.py sees it).
~rv_shell ¦ x-screen-not-drawn ¦             screen_on(hw);⏎            show_again(hw); ¦             screen_on(hw);
# Outside the proofs: the processors' cells are not drawn again (the same).
~rv_screen ¦ x-screen-cells-left-out ¦     while index < 512 && index < hw_cpus(hw) { ¦     while index < 0 && index < hw_cpus(hw) {
# `rv_volumes::find_name` claims slot 0 matched when no volume has the name.
rv_volumes ¦ vol-find-name-absent ¦     Outcome::Refused⏎}⏎⏎/// Checks whether name ¦     *vol = 0;⏎    Outcome::Done⏎}⏎⏎/// Checks whether name
# `rv_volumes::find_name` checks only the first half of the name.
rv_volumes ¦ vol-find-name-half ¦         if words[0] == VOLUME && words[2] == lo && words[3] == hi { ¦         if words[0] == VOLUME && words[2] == lo {
# `rv_volumes::find_name` skips volume 0.
rv_volumes ¦ vol-find-name-skips-zero ¦     let mut i: u64 = 0;⏎    while i < VOLUMES {⏎        if !disk.read(TABLE + i, &mut words) { ¦     let mut i: u64 = 1;⏎    while i < VOLUMES {⏎        if !disk.read(TABLE + i, &mut words) {
# A refused read writes to the caller's buffer; and a refused format forgets the counts.
rv_volumes ¦ hand-read-refused ¦         Place::Wrong => Outcome::Refused,⏎        Place::Unread ¦         Place::Wrong => { if to.len() > 0 { to[0] = 1; } Outcome::Refused },⏎        Place::Unread
# The same again, as said above the one before: format first.
rv_volumes ¦ hand-format-first ¦     if chunks > CHUNKS || disk.sectors() < DATA + chunks * CHUNK_SECTORS {⏎        return Outcome::Refused;⏎    }⏎    forget(refs); ¦     forget(refs);⏎    if chunks > CHUNKS || disk.sectors() < DATA + chunks * CHUNK_SECTORS {⏎        return Outcome::Refused;⏎    }
# `rv_area::make_named` drops the name when calling `create_volume`.
rv_area ¦ area-make-named-drops-name ¦     let outcome = create_volume(&mut area, vol, sectors, lo, hi, &mut volumes.work.buffer); ¦     let outcome = create_volume(&mut area, vol, sectors, 0, 0, &mut volumes.work.buffer);
# `rv_area::make_named` omits the name from `area_means`.
rv_area ¦ area-make-named-no-means-name ¦     let name = [lo, hi];⏎    area_means(&volumes.leave, &mut volumes.medium, CREATE, vol, sectors, &name);⏎    let mut area = Area { hw, slots: &mut *slots, medium: replace(&mut volumes.medium, area_none()) };⏎    let outcome = create_volume(&mut area, vol, sectors, lo, hi, &mut volumes.work.buffer); ¦     let name = [lo, hi];⏎    area_means(&volumes.leave, &mut volumes.medium, CREATE, vol, sectors, &[]);⏎    let mut area = Area { hw, slots: &mut *slots, medium: replace(&mut volumes.medium, area_none()) };⏎    let outcome = create_volume(&mut area, vol, sectors, lo, hi, &mut volumes.work.buffer);
# `rv_area::find_named` returns 0 when no volume matches.
rv_area ¦ area-find-named-returns-zero ¦         Outcome::Done => vol,⏎        Outcome::Refused => VOLUMES, ¦         Outcome::Done => vol,⏎        Outcome::Refused => 0,
# `rv_area::find_named` returns the next volume slot instead of the lowest matching one.
rv_area ¦ area-find-named-non-lowest ¦         Outcome::Done => vol,⏎        Outcome::Refused => VOLUMES, ¦         Outcome::Done => (vol + 1) % VOLUMES,⏎        Outcome::Refused => VOLUMES,
# `rv_area::unused` skips volume 0 instead of returning the lowest free slot.
rv_area ¦ area-unused-skips-slot ¦     let mut vol: u64 = 0;⏎    while vol < VOLUMES {⏎        let sectors = size_of( ¦     let mut vol: u64 = 1;⏎    while vol < VOLUMES {⏎        let sectors = size_of(
# Outside the proofs: `list_candidates` separates listed completion candidates with one space instead of two
# (what is listed on the screen/serial port is not in any contract; `tools/shell-demo.py`'s `completion` scenario sees it).
~rv_shell ¦ x-tab-list-order ¦             if row.len > 0 {⏎                add_text(&mut row, b"  ");⏎            } ¦             if row.len > 0 {⏎                add_text(&mut row, b" ");⏎            }
# Outside the proofs: `render_report` prints `free_mib` where `allocated_mib` belongs (what is printed to the
# serial port/screen is not tied to `ReportStats` in any contract; `tools/shell-demo.py`'s `report` scenario sees it).
~rv_shell ¦ x-report-prints-free-as-allocated ¦     add_number(&mut line, stats.allocated_mib); ¦     add_number(&mut line, stats.free_mib);
# Outside the proofs: `show_report` probes `area_present` instead of `area_ready` (the six hardware/USB probes
# carry no contract; `tools/volumes-usb.py`'s replugged-before-reload `system report` check sees it).
~rv_shell ¦ x-report-usb-ready-uses-present ¦     let usb_ready = on_usb && area_ready(hw); ¦     let usb_ready = on_usb && area_present(hw);
# Outside the proofs: `rv_usb::area_ready` drops its `LEFT_US == 0` test (`area_ready` carries no contract;
# `tools/volumes-usb.py`'s replugged-before-reload `system report` check sees it).
~rv_usb ¦ x-usb-area-ready-ignores-left ¦     hw_word_get(hw, LEFT_US) == 0 && area_on(hw) < MOST ¦     area_on(hw) < MOST
# Outside the proofs: `rv_usb::area_ready` clears `LEFT_US` like `area_again` (`hw_word_put` is declared no_effects;
# `tools/volumes-usb.py`'s replugged-before-reload `system report` and subsequent `stor read alpha 5` check see it).
~rv_usb ¦ x-usb-area-ready-clears-left ¦     hw_word_get(hw, LEFT_US) == 0 && area_on(hw) < MOST ¦     hw_word_put(hw, LEFT_US, 0);⏎    area_on(hw) < MOST
# A USB command goes out as one of 10 bytes when it has 16.
rv_usb ¦ usb-command-cut ¦ wrap(tag, ask.len, into, ask.long,  ¦ wrap(tag, ask.len, into, 10, 
# USB: the partition is machine 0's.
rv_usb ¦ copy-usb-other-partition ¦     let from = hw_disk_at(hw, vm, 0);⏎    let sectors = hw_disk_sectors(hw, vm);⏎    let ask ¦     let from = hw_disk_at(hw, 0, 0);⏎    let sectors = hw_disk_sectors(hw, vm);⏎    let ask
# A USB disk's request that was given up ends the one that has its slot by now.
rv_usb ¦ slot-given-up-ends ¦ if slots.busy[slot as usize] != 1 || disk_of(&slots.on, slots.vm[slot as usize]) != device { ¦ if disk_of(&slots.on, slots.vm[slot as usize]) != device {
# A USB disk's request that ended still counts as waiting.
rv_usb ¦ slot-usb-stays-busy ¦     put(hw, device, NOW, 0);⏎    slots.busy[slot as usize] = 0; ¦     put(hw, device, NOW, 0);
# A USB disk is given a request that has ended.
rv_usb ¦ slot-usb-any-next ¦ if slots.busy[slot as usize] == 1 && disk_of(&slots.on, slots.vm[slot as usize]) == device ¦ if disk_of(&slots.on, slots.vm[slot as usize]) == device
# A USB disk that broke down is taken to have done its work.
rv_usb ¦ verdict-broken-good ¦             if reason == 5 && slots.kind[slot as usize] == FLUSH { ¦             if reason == 5 {
# The command goes to the USB drive in the next place.
rv_usb ¦ hand-usb-device ¦     give_slot(hw, bells, slots, from, device, &ask, ¦     give_slot(hw, bells, slots, from, (device + 1) % 16, &ask,
# The command is written where the USB drive in place 0 has its own.
rv_usb ¦ x-usb-wrap-elsewhere ¦     let at = WRAPS + device * 256;⏎    board_put ¦     let at = WRAPS;⏎    board_put
# The size of machine 0's disk counts for all.
rv_usb ¦ hand-usb-capacity ¦ let sectors = hw_disk_sectors(hw, vm);⏎    let ask ¦ let sectors = hw_disk_sectors(hw, 0);⏎    let ask
# A command of 16 bytes is said to have 10.
rv_usb ¦ hand-usb-command-len ¦  + long * 0x1_0000_0000_0000 +  ¦  + 10 * 0x1_0000_0000_0000 + 
# What is to be written is sent as what is to be read.
rv_usb ¦ hand-usb-way ¦     let way: u64 = if into { 0x80 } else { 0 }; ¦     let way: u64 = 0x80;
# The USB controller is told that its contexts are at the start of memory.
rv_usb ¦ hand-usb-lists ¦ steer(hw, at + 0x30, base + LISTS, 2048, 0); ¦ steer(hw, at + 0x30, LISTS, 2048, 0);
# It is lent pages for itself that are past the buffer.
rv_usb ¦ hand-usb-spares ¦ base + SPARE + i * 4096, 4096); ¦ base + SPARE + i * 0x1_0000, 4096);
# What a disk answers goes where it was not told to.
rv_usb ¦ hand-usb-answer ¦     let at = hw_buffer_at(hw) + WRAPS + device * 256 + 64; ¦     let at = WRAPS + device * 256 + 64;
# The controller goes on in a ring that is not there.
rv_usb ¦ hand-usb-next ¦     let good = went_well(command(hw, board, next, MOVE | slot)); ¦     let good = went_well(command(hw, board, 4096, MOVE | slot));
# Outside the proofs: a machine gets no root drive unless its size was typed. When it gets one depends on the partitions, of which the contracts say
# nothing (tools/volumes-root.py sees it).
~rv_shell ¦ x-root-never ¦ if none { 0 } else { ROOT_MIB }; ¦ if none { 0 } else { 0 };
# Outside the proofs: every volume counts as one without the cloud image, which then does not start (which files a machine starts with is in no
# contract; tools/volumes-demo.py --linux sees it).
~rv_shell ¦ x-start-no-cloud ¦     if has_label(&disks.volumes.work.words, to - from + 1) { CLOUD } ¦     if has_label(&disks.volumes.work.words, to - from + 1) { ANOTHER }
# Outside the proofs: the label of the file system is not looked at, so that Linux waits for a root device that is not there (the same;
# tools/volumes-root.py --other sees it).
~rv_shell ¦ x-start-any-label ¦     if has_label(&disks.volumes.work.words, to - from + 1) { CLOUD } else { other } ¦     CLOUD
# Outside the proofs: a table's first entry counts though it is not in use (the same; the review's).
~rv_shell ¦ x-start-unused-entry ¦     (words[128] != 0 || words[129] != 0) && from >= ¦     from >=
# Outside the proofs: a file system counts though it is longer than its partition (the same).
~rv_shell ¦ x-start-cut-partition ¦         && words[2176] >> 32 != 0 && words[2176] >> 32 <= long / block ¦         && words[2176] >> 32 != 0
# Outside the proofs: the upper half of a file system's count of blocks is not looked at (the same; the review's).
~rv_shell ¦ x-start-long-count ¦     if words[2188] / 0x80 % 2 == 1 && words[2218] % 0x1_0000_0000 != 0 { ¦     if words[2188] / 0x80 % 2 == 2 {
# Outside the proofs: the sum of a table's header is not looked at, which Linux does (the same).
~rv_shell ¦ x-start-any-sum ¦     if crc_word(sum, words[75], 32) ^ 0xffff_ffff != words[66] % 0x1_0000_0000 { ¦     if crc_word(sum, words[75], 32) > 0xffff_ffff {
# Outside the proofs: that the drive did not say which volumes there are is told as if every number were taken (what is printed is in no contract;
# tools/volumes-usb.py sees it).
~rv_shell ¦ x-root-lookup-hidden ¦     let to = unused(&mut disks.volumes, hw, &mut disks.slots);⏎    if !disks.volumes.usable {⏎        put_text(hw, b"not created: the drive did not say which volumes there are\r\n"); ¦     let to = unused(&mut disks.volumes, hw, &mut disks.slots);⏎    if !disks.volumes.usable {⏎        put_text(hw, b"not created: every volume's number is taken\r\n");
# `start` starts a machine with one processor, whatever `create` was given.
rv_shell ¦ count-start-one ¦ size * 0x10_0000, vms.vcpus[slot], kind); ¦ size * 0x10_0000, 1, kind);
# It starts it with as many as machine 0 has.
rv_shell ¦ count-start-other ¦ size * 0x10_0000, vms.vcpus[slot], kind); ¦ size * 0x10_0000, vms.vcpus[0], kind);
# The ports that led to a deleted machine still do, to the next one with its number, and another machine's are closed.
rv_shell ¦ way-stays-after-delete ¦             close(&mut shell.ways, target); ¦             close(&mut shell.ways, (target + 1) % 64);
# `net unforward` opens a port to a machine.
rv_shell ¦ way-by-other-word ¦ forward(&mut shell.ways, first, second, 0) ¦ forward(&mut shell.ways, first, second, 1)
# A port is led to a machine that is not there.
rv_shell ¦ way-to-nobody ¦         } else if shell.vms.state[target as usize] == ABSENT {⏎            shell.told = NOT_SO;⏎            put_text(hw, b"there is no virtual machine with that number\r\n");⏎        } else if leads( ¦         } else if shell.vms.state[target as usize] == ABSENT {⏎            shell.told = NOT_SO;⏎            let _ = forward(&mut shell.ways, first, target, third);⏎            put_text(hw, b"there is no virtual machine with that number\r\n");⏎        } else if leads(
# Enter forgets the line.
rv_shell ¦ line-not-obeyed ¦         let answer = obey(hw, layout, shell, disks, fours, sixes); ¦         shell.typed.len = 0;⏎        let answer = obey(hw, layout, shell, disks, fours, sixes);
# The console shows machine 0, and the keys go to the one that was asked for.
rv_shell ¦ console-of-0 ¦             attach(hw, &mut shell.term, target); ¦             attach(hw, &mut shell.term, 0);
# `start` says that it failed, and does nothing.
rv_shell ¦ fails-untried-start ¦         shell.told = start_vm(hw, layout, &mut shell.wires, &mut shell.vms, disks, target, forgotten); ¦         shell.told = FAILED;
# `stop` says that it failed, and does nothing.
rv_shell ¦ fails-untried-stop ¦         shell.told = stop_vm(hw, &mut shell.vms, target); ¦         shell.told = FAILED;
# `delete` says that it failed, and does nothing.
rv_shell ¦ fails-untried-delete ¦     wipe(hw, layout, number);⏎ ¦     return FAILED;⏎
# `create` looks for room only at the start of the pool.
rv_shell ¦ fails-create-first-place ¦     while i < MAX_VMS && !found { ¦     while i < 0 && !found {
# `create` finds no room behind the last machine.
rv_shell ¦ fails-create-last-place ¦     while i < MAX_VMS && !found { ¦     while i < MAX_VMS - 1 && !found {
# A machine of an odd number of MiB is made, which no page of 2 MiB maps to its end.
rv_shell ¦ fits-create-odd ¦ add(hw, &mut shell.vms, second + second % 2, third, ¦ add(hw, &mut shell.vms, second, third,
# A machine of 4 GiB is put where no page of 1 GiB begins.
rv_shell ¦ fits-create-between ¦ if size > 3072 { (place ¦ if size > 4096 { (place
# A machine is started with one processor more than it has, so perhaps with 65.
rv_shell ¦ fits-start-one-more ¦ vms.vcpus[slot], kind); ¦ vms.vcpus[slot] + 1, kind);
# The pool begins 1 MiB later, where no page of 2 MiB begins.
rv_shell ¦ fits-pool-odd ¦ no_vms(pool * 1024, ¦ no_vms(pool * 1024 + 1,
# A machine is not started at all, and that is said to have failed.
rv_shell ¦ hand-start-fails ¦ let status = rv_vm::start(hw, layout, number, base * 0x10_0000, size * 0x10_0000, vms.vcpus[slot], kind); ¦ let status = STARTED + 1;
# A key goes to machine 0, whichever is shown; or another key goes; or none.
rv_shell ¦ hand-key-to-0 ¦ send_key(hw, &mut shell.sent, shell.attached, key); ¦ send_key(hw, &mut shell.sent, 0, key);
# The same again, as said above the one before: key other.
rv_shell ¦ hand-key-other ¦ send_key(hw, &mut shell.sent, shell.attached, key); ¦ send_key(hw, &mut shell.sent, shell.attached, key + 1);
# The same again, as said above the one before: key lost.
rv_shell ¦ hand-key-lost ¦         send_key(hw, &mut shell.sent, shell.attached, key);⏎ ¦
# The arrows send the wrong letters.
rv_shell ¦ hand-key-arrow ¦ = [65, 66, 67, 68, 72, 70, 50, 51, 53, 54]; ¦ = [66, 65, 67, 68, 72, 70, 50, 51, 53, 54];
# `boot` gives the processors back, and with them the machines' memory, even if a machine did not stop.
rv_shell ¦ pool-with-machines ¦ a virtual machine does not stop: system reboot instead\r\n");⏎            return NEXT_KEY; ¦ a virtual machine does not stop: system reboot instead\r\n");
# Outside the proofs: every disk is started as the cloud image, as it was before a machine had a root drive: Linux waits for a root device that is
# not there (the same; tools/volumes-root.py sees it).
~rv_vm ¦ x-vm-always-cloud ¦     let disk = disk_sectors(hw, vm % 64) != 0 && get(hw, vm, VM_CLOUD) == START_CLOUD && ¦     let disk = disk_sectors(hw, vm % 64) != 0 &&

# ---- Codex's fourth round: from the helper that is asked rightly to what it does

# What came from the disk is copied from the first request's buffer.
rv_vm ¦ copy-other-buffer ¦ if slot == FIRMWARE { 0 } else { slot_buffer(slot) } ¦ if slot == FIRMWARE { 0 } else { slot_buffer(0) }
# A request to read is written down as one to write.
rv_vm ¦ copy-read-is-write ¦     slots.kind[slot as usize] = if request.kind == 1 { READ } else if request.kind == 2 { WRITE } ¦     slots.kind[slot as usize] = if request.kind == 1 { WRITE } else if request.kind == 2 { READ }
# What the firmware read is for machine 0, whoever asked.
rv_vm ¦ copy-firmware-to-0 ¦     let status = outcome(slots, slot, done);⏎    let vm = slots.vm[slot as usize] % 64; ¦     let status = outcome(slots, slot, done);⏎    let vm = 0;
# A kept register is changed just before it is given back.
rv_vm ¦ kept-rax-of-0 ¦     give_registers(saved, regs, slot);⏎ ¦     saved.rax[slot as usize] = saved.rax[0];⏎    give_registers(saved, regs, slot);⏎
# The vector state, the debug registers and the MSRs are not kept.
rv_vm ¦ kept-no-context ¦     keep_registers(saved, regs, slot);⏎    hw_slot_keep(hw, slot, regs); ¦     keep_registers(saved, regs, slot);
# A frame is copied from another place in the buffer, where another machine's may be.
rv_vm ¦ copy-frame-other-place ¦ chain(hw, layout, base, size, rings, head, from, FRAME + len, true) ¦ chain(hw, layout, base, size, rings, head, 0, FRAME + len, true)
# What a disk is to write is copied to the first request's buffer.
rv_vm ¦ copy-write-other-buffer ¦ else { COUNT }, data_of(slot), MOST_BYTES ¦ else { COUNT }, data_of(0), MOST_BYTES
# What a disk is to write is copied the other way, over the machine's data.
rv_vm ¦ copy-write-backwards ¦ if asked.kind == 1 { TO_BUFFER } ¦ if asked.kind == 1 { FROM_BUFFER }
# Another place's vector state, debug registers and MSRs are put back.
rv_vm ¦ kept-context-of-0 ¦     hw_slot_load(hw, slot); ¦     hw_slot_load(hw, 0);
# The kept fields are changed before they are given back.
rv_vm ¦ kept-fields-changed ¦     give_registers(saved, regs, slot);⏎ ¦     saved.entry[slot as usize] = 1;⏎    give_registers(saved, regs, slot);⏎

# ---- Codex's fifth round
# The first of the place's fields, RIP among them, are place 0's when they are given back.
rv_vm ¦ kept-rip-of-0 ¦     if !restore(hw, saved, slot) { ¦     saved.fields[(slot * 51 + 5) as usize] = saved.fields[5];⏎    if !restore(hw, saved, slot) {
# What came for a virtual processor is taken from its words and dropped.
rv_vm ¦ came-is-dropped ¦     set_own(local, slot, OWN_WAITING + i, waiting | came); ¦     set_own(local, slot, OWN_WAITING + i, waiting);
# A delivery takes the other interrupts of its word along.
rv_vm ¦ delivery-clears-word ¦         mark(local, slot, OWN_WAITING, vector, false); ¦         set_own(local, slot, OWN_WAITING + vector / 64, 0);
# The timer's interrupt waits before its time, and the deadline stands.
rv_vm ¦ timer-rings-early ¦     let deadline = own(local, slot, OWN_DEADLINE);⏎    if deadline != 0 && now >= deadline { ¦     let deadline = own(local, slot, OWN_DEADLINE);⏎    if deadline != 0 && now < deadline {⏎        let entry = own(local, slot, OWN_TIMER);⏎        if !bit(entry, 16) && entry % 256 >= 32 {⏎            mark(local, slot, OWN_WAITING, entry % 256, true);⏎        }⏎    }⏎    if deadline != 0 && now >= deadline {
# A timer that has gone off has another interrupt wait too.
rv_vm ¦ timer-rings-another ¦             mark(local, slot, OWN_WAITING, entry % 256, true); ¦             mark(local, slot, OWN_WAITING, entry % 256, true);⏎            mark(local, slot, OWN_WAITING, 40, true);
# The timer is not looked at.
rv_vm ¦ timer-not-looked-at ¦     gather(hw, local, slot, vm, k);⏎    alarm(local, slot, now); ¦     gather(hw, local, slot, vm, k);

# ---- first values, urgency, reasons to fail
# A virtual processor that a SIPI starts begins one byte into its page.
rv_vm ¦ first-rip ¦         if real { 0 } else { KERNEL } ¦         if real { 1 } else { KERNEL }
# Linux is started with the limits of real mode.
rv_vm ¦ first-limits ¦         if real { 0xffff } else { 0xffff_ffff } ¦         0xffff
# The base of CS is that of another page than the SIPI names.
rv_vm ¦ first-page ¦         if real { page * 0x1000 } else { 0 } ¦         if real { page * 0x100 } else { 0 }
# Linux finds something else in RBX than the boot protocol asks for.
rv_vm ¦ first-rbx ¦     saved.rbx[s] = 0; ¦     saved.rbx[s] = 1;
# Linux is told of its boot parameters 4 KiB further on.
rv_vm ¦ first-rsi ¦ if sipi == 0 { BOOT_PARAMS } else { 0 }, signature ¦ if sipi == 0 { SETUP_DATA } else { 0 }, signature
# A virtual processor that starts is still halted.
rv_vm ¦ first-halted ¦     first_fields(saved, slot, sipi);⏎    set_own(local, slot, OWN_HALTED, 0); ¦     first_fields(saved, slot, sipi);⏎    set_own(local, slot, OWN_HALTED, 1);
# The most urgent interrupts, those from 192 on, are not looked at.
rv_vm ¦ urgent-last-word ¦     let mut i: u64 = 4;⏎    while i > 0 {⏎        i -= 1;⏎        let word = own(local, slot, first + i); ¦     let mut i: u64 = 3;⏎    while i > 0 {⏎        i -= 1;⏎        let word = own(local, slot, first + i);
# Of the interrupts in a word the top one is not looked at.
rv_vm ¦ urgent-top-bit ¦             let mut b: u64 = 64; ¦             let mut b: u64 = 63;
# What came for a virtual processor is taken out of the shared word, and other bits are added.
rv_vm ¦ came-is-others ¦             join(local, slot, i, came); ¦             join(local, slot, i, came / 2);
# What came is taken out of the shared word and forgotten.
rv_vm ¦ came-is-forgotten ¦             join(local, slot, i, came); ¦             join(local, slot, i, 0);
# The empty head of a frame for a machine reaches into the frame.
rv_vm ¦ blank-long ¦     while i < FRAME {⏎        hw_buffer_put(hw, from + i, 0); ¦     while i < FRAME + 2 {⏎        hw_buffer_put(hw, from + i, 0);
# A new request takes a slot whose own still waits.
rv_vm ¦ slot-taken-over ¦ if slots.busy[slot as usize] == 0 && slots.waits[slot as usize] != 1 { ¦ if slots.busy[slot as usize] == 0 {
# A processor that has room is passed over, so that a machine may not start though it could.
rv_vm ¦ few-skips-one ¦         if cpu != me {⏎            let count = load_of(hw, cpu); ¦         if cpu != me && cpu != 1 {⏎            let count = load_of(hw, cpu);
# The shell's processor is given virtual processors, which it never runs.
rv_vm ¦ few-gives-shell ¦         if cpu != me {⏎            let count = load_of(hw, cpu); ¦         if cpu <= me || cpu > me {⏎            let count = load_of(hw, cpu);
# The last place of a processor is never used.
rv_vm ¦ few-last-place ¦             if count < SLOTS && rank < fewest { ¦             if count < SLOTS - 1 && rank < fewest {
# A processor with no room is taken, as only its rank is looked at.
rv_vm ¦ kind-full-taken ¦             if count < SLOTS && rank < fewest { ¦             if rank < fewest {
# Processors of another kind are never taken, so a start says that too few places are free though these have some.
rv_vm ¦ kind-others-never ¦     let mut fewest: u64 = 2 * SLOTS; ¦     let mut fewest: u64 = SLOTS;
# Outside the proofs: shared words. Machines are given to processors of both kinds alike (compiled: `on those that are left, and one more on the first, but on no E core`).
~rv_vm ¦ kind-no-preference ¦             let rank = count + if its == 0 || its == kind { 0 } else { SLOTS }; ¦             let rank = count + if its == 0 || its == kind { 0 } else { 0 };
# Outside the proofs: shared words. A processor that did not say yet of what kind it is is taken for one of the shell's (compiled: the same).
~rv_vm ¦ kind-not-asked ¦     while tries < 512 && best < 512 && hw_word_get(hw, CPU_KIND + best) == 0 ¦     while tries < 0 && best < 512 && hw_word_get(hw, CPU_KIND + best) == 0
# Outside the proofs: what a processor says of itself is in no contract. Each core's own row of the hardware feedback table is in the profile, so that two P cores count as two kinds
# (compiled: `words that another P core offers otherwise`).
~rv_vm ¦ kind-feedback-row ¦             id[3] = id[3] % 0x1_0000; ¦             id[3] = id[3] % 0x1000_0000;
# Outside the proofs: shared words. The shell's processor does not say of what kind it is, so all others count as of another one (vm-clone.py --part private).
~ratvisor ¦ kind-shell-untold ¦         tell_kind(hw, &config, hw_index(hw) % 512); ¦         let _ = hw_index(hw);
# Of more than 256 processors, the others are not looked at.
rv_vm ¦ few-half ¦     if cpus > 512 {⏎        cpus = 512;⏎    }⏎    let mut best ¦     if cpus > 256 {⏎        cpus = 256;⏎    }⏎    let mut best
# A processor that does not answer is told as too few places.
rv_vm ¦ few-instead-of-no-answer ¦ if stop(hw, vm) { NO_ANSWER } ¦ if stop(hw, vm) { TOO_FEW }
# A place counts as taken before it is looked at.
rv_vm ¦ few-counts-free ¦         if hw_given(hw, cpu, slot) != 0 {⏎            count += 1; ¦         if hw_given(hw, cpu, slot) != 0 || slot == 0 {⏎            count += 1;
# A machine is told that its request is done, though the drive said that the last part failed.
rv_vm ¦ verdict-failed-told-done ¦     if done == slot && slots.done[slot as usize] >= ¦     if slots.done[slot as usize] >=
# A machine is told that its request is done after the first part.
rv_vm ¦ verdict-part-told-done ¦     if done == slot && slots.done[slot as usize] >= slots.all[slot as usize] { 0 } ¦     if done == slot { 0 }
# A machine is told that its request failed, though it is done.
rv_vm ¦ verdict-done-told-failed ¦ slots.done[slot as usize] >= slots.all[slot as usize] { 0 } ¦ slots.done[slot as usize] > slots.all[slot as usize] { 0 }
# A machine is told that every request is done.
rv_vm ¦ verdict-always-done ¦ finish(hw, layout, turns, slots, slot, head, base, size, vm, status); ¦ finish(hw, layout, turns, slots, slot, head, base, size, vm, 0);
# A new request begins with the tries of the one before it.
rv_vm ¦ retry-left-over ¦     slots.tries[slot as usize] = 0; ¦     let _ = slots.tries[slot as usize];
# From here on: what one step hands to the next. The step itself is right, but is given, or tells, something else.
# A request is taken into the buffer of another.
rv_vm ¦ hand-take-buffer ¦ let request = take(hw, layout, turns, base, size, vm, slot); ¦ let request = take(hw, layout, turns, base, size, vm, 0);
# Every part of a request goes to the start of the buffer, over the one before.
rv_vm ¦ hand-part-offset ¦ at, from + bytes, len, what == FROM_BUFFER); ¦ at, from, len, what == FROM_BUFFER);
# A part that is not there is counted.
rv_vm ¦ hand-part-gap ¦             bytes += len; ¦             bytes += len + 1;
# The sector that was asked for is forgotten.
rv_vm ¦ hand-parsed-sector ¦ vm, sector: asked.sector, bytes, head, header, ¦ vm, sector: 0, bytes, head, header,
# The sector is read from the wrong place of the request.
rv_vm ¦ hand-sector-place ¦ let low = ask_four(hw, layout, base, size, at + 8); ¦ let low = ask_four(hw, layout, base, size, at);
# A request to write is told as one to read.
rv_vm ¦ hand-parsed-kind ¦ Request { kind: asked.kind + 1, slot, vm, ¦ Request { kind: 1, slot, vm,
# A request of one machine is told as machine 0's.
rv_vm ¦ hand-parsed-machine ¦ Request { kind: asked.kind + 1, slot, vm, ¦ Request { kind: asked.kind + 1, slot, vm: 0,
# A flush is told as if another place asked for it.
rv_vm ¦ hand-parsed-flush ¦ return Request { kind: 3, slot, vm, ¦ return Request { kind: 3, slot: 0, vm,
# A request past the disk's end is let through.
rv_vm ¦ hand-past-end ¦ || bytes / 512 > sectors - asked.sector {⏎        refuse( ¦ {⏎        refuse(
# The firmware's answer ends the request in slot 0.
rv_vm ¦ hand-firmware-caller ¦ slot_end(hw, layout, turns, slots, FIRMWARE, if answer ¦ slot_end(hw, layout, turns, slots, 0, if answer
# An answer of the firmware is taken though nothing waits for one.
rv_vm ¦ hand-firmware-unasked ¦     if slots.waits[FIRMWARE as usize] != 1 {⏎        return;⏎    } ¦
# A machine is told twice that its request has ended.
rv_vm ¦ hand-duplicate-end ¦         slot_end(hw, layout, turns, slots, slot, if good { slot } else { 64 });⏎ ¦         slot_end(hw, layout, turns, slots, slot, if good { slot } else { 64 });⏎        slot_end(hw, layout, turns, slots, slot, if good { slot } else { 64 });⏎
# It is not written down that the machine was told.
rv_vm ¦ hand-end-stays-open ¦     slots.waits[slot as usize] = 0;⏎    let anew ¦     let anew
# A request is recorded, but not that the machine waits.
rv_vm ¦ hand-record-not-open ¦ slots.waits[slot as usize] = 1; ¦ slots.waits[slot as usize] = 0;
# A machine that changed its request since gets more than it asked for: what is left of another's.
rv_vm ¦ hand-leak-old-data ¦ let most = if all > MOST_BYTES { MOST_BYTES } else { all }; ¦ let most = MOST_BYTES;
# Taking a request copies up to twice as much as the buffer has room for.
rv_vm ¦ path-take-past-most ¦ data_of(slot), MOST_BYTES, &mut last); ¦ data_of(slot), MOST_BYTES * 2, &mut last);
# A hung drive's request is answered with what the buffer holds, which is another request's.
rv_vm ¦ path-hung-shows-buffer ¦     refuse(hw, layout, turns, base, size, vm, request.head, request.anew, 1);⏎    let_go(hw, vm);⏎    true ¦     let rings = ring_at(hw, vm, size, DISK);⏎    if rings != 0 {⏎        chain(hw, layout, base, size, rings, request.head, data_of(VOLUME_SLOT), request.bytes % MOST_BYTES, true);⏎    }⏎    refuse(hw, layout, turns, base, size, vm, request.head, request.anew, 1);⏎    let_go(hw, vm);⏎    true
# A hung drive's request is told as done.
rv_vm ¦ path-hung-told-good ¦     refuse(hw, layout, turns, base, size, vm, request.head, request.anew, 1);⏎    let_go(hw, vm);⏎    true ¦     refuse(hw, layout, turns, base, size, vm, request.head, request.anew, 0);⏎    let_go(hw, vm);⏎    true
# A hung drive's request is taken into another slot's part of the buffer, which a drive may be using.
rv_vm ¦ path-hung-other-buffer ¦     let request = take(hw, layout, turns, base, size, vm, VOLUME_SLOT);⏎    if request.kind == 0 {⏎        let_go(hw, vm);⏎        return false; ¦     let request = take(hw, layout, turns, base, size, vm, 0);⏎    if request.kind == 0 {⏎        let_go(hw, vm);⏎        return false;
# A volume's request is copied to the machine a second time, whatever way its parts go and whether or not it was read.
rv_vm ¦ path-volume-copied-twice ¦     let good = serve_volume(disks, hw, vm, kind, request.sector, request.bytes, at); ¦     let rings = ring_at(hw, vm, size, DISK);⏎    if rings != 0 {⏎        chain(hw, layout, base, size, rings, request.head, data_of(0), MOST_BYTES, true);⏎    }⏎    let good = serve_volume(disks, hw, vm, kind, request.sector, request.bytes, at);
# A volume's request is taken into another slot's part of the buffer, which a drive may be using.
rv_vm ¦ path-volume-other-buffer ¦     let request = take(hw, layout, turns, base, size, vm, VOLUME_SLOT);⏎    let_go(hw, vm);⏎    if request.kind == 0 {⏎        return false;⏎    }⏎    let kind ¦     let request = take(hw, layout, turns, base, size, vm, 0);⏎    let_go(hw, vm);⏎    if request.kind == 0 {⏎        return false;⏎    }⏎    let kind
# ---- rv_vm: whom an interrupt is sent to
# An interrupt is written down for another vector.
rv_vm ¦ posts-word ¦ vcpu(vm, k, vector / 64), bit_of(vector % 64) ¦ vcpu(vm, k, 0), bit_of(vector % 64)
# And so here.
rv_vm ¦ posts-bit ¦ bit_of(vector % 64) ¦ bit_of(vector % 32)
# A command of one machine reaches the next one's processors.
rv_vm ¦ posts-other-machine ¦         call_one(hw, vm, k, i, value); ¦         call_one(hw, vm + 1, k, i, value);
# The machine's last processor gets nothing.
rv_vm ¦ posts-not-last ¦         call_one(hw, vm, k, i, value); ¦         if i + 1 < count {⏎            call_one(hw, vm, k, i, value);⏎        }
# The destination that means everyone reaches nobody.
rv_vm ¦ posts-everyone ¦         to == i || to == 0xffff_ffff ¦         to == i
# What is for everyone else is for the sender too.
rv_vm ¦ posts-but-self ¦     } else {⏎        i != k⏎    } ¦     } else {⏎        true⏎    }
# A processor that sends itself an INIT gets it.
rv_vm ¦ posts-init-itself ¦     if i == k {⏎        return;⏎    }⏎    if kind == 5 ¦     if i == k && kind == 6 {⏎        return;⏎    }⏎    if kind == 5
# A SIPI has a processor start at page 0.
rv_vm ¦ posts-sipi-page ¦ VCPU_SIPI), 0x100 + value % 0x100) ¦ VCPU_SIPI), 0x100)
# An INIT is written down as a SIPI.
rv_vm ¦ posts-init-word ¦ hw_word_tell(hw, vcpu(vm, i, VCPU_INIT), 1); ¦ hw_word_tell(hw, vcpu(vm, i, VCPU_SIPI), 1);
# The end of an INIT is taken for another one.
rv_vm ¦ posts-init-end ¦ (value / 0x8000 % 2 == 0 || value / 0x4000 % 2 == 1) ¦ (value / 0x8000 % 2 == 1 || value / 0x4000 % 2 == 1)
# An interrupt to itself goes to the first processor.
rv_vm ¦ posts-itself-first ¦         post(hw, vm, k, value % 0x100);⏎    }⏎} ¦         post(hw, vm, 0, value % 0x100);⏎    }⏎}
# A device of one machine interrupts another.
rv_vm ¦ posts-device-other-machine ¦         post(hw, vm, to, vector); ¦         post(hw, vm + 1, to, vector);
# The half of the command that has the destination is lost.
rv_vm ¦ posts-half ¦ regs.rax % 0x1_0000_0000 + regs.rdx % 0x1_0000_0000 * 0x1_0000_0000;⏎        apic_write ¦ regs.rax % 0x1_0000_0000;⏎        apic_write
# What a guest asks is done for machine 0.
rv_vm ¦ posts-of-0 ¦         apic_write(hw, local, vm, k, count, slot, index, value); ¦         apic_write(hw, local, 0, k, count, slot, index, value);
# ---- rv_vm: what a virtual processor had when it left the processor is what it goes on with
# Between two turns nothing changes what is kept for the others: not when one is loaded,
rv_vm ¦ turns-load-touches-next ¦     hw_slot_load(hw, slot);⏎    if ¦     hw_slot_load(hw, slot);⏎    saved.rax[((slot + 1) % 16) as usize] = saved.rax[slot as usize];⏎    if
# nor when one is kept,
rv_vm ¦ turns-keep-touches-next ¦     hw_slot_keep(hw, slot, regs);⏎ ¦     hw_slot_keep(hw, slot, regs);⏎    saved.rcx[((slot + 1) % 16) as usize] = regs.rcx;⏎
# nor when a place is given to another machine.
rv_vm ¦ turns-order-touches-next ¦     saved.afresh[slot as usize] = 1;⏎    clear_place(local, slot);⏎    // The machine is held ¦     saved.afresh[slot as usize] = 1;⏎    saved.rbx[((slot + 1) % 16) as usize] = 0;⏎    clear_place(local, slot);⏎    // The machine is held
# Who gets a place starts anew: it does not go on with what the one before it had.
rv_vm ¦ turns-new-one-goes-on ¦     // Whoever comes here next starts anew.⏎    saved.afresh[slot as usize] = 1; ¦     // Whoever comes here next starts anew.⏎    saved.afresh[slot as usize] = 0;
# The first of a machine starts anew by the mark in its place.
rv_vm ¦ turns-first-goes-on ¦     saved.afresh[s] = 1; ¦     saved.afresh[s] = 0;
# One that ended without being kept does not go on with an older state.
rv_vm ¦ turns-ended-goes-on ¦             never(&mut saved, chosen);⏎ ¦ 
# The one that ran is kept before another is loaded.
rv_vm ¦ turns-switch-unkept ¦         if chosen != loaded || saved.afresh[(chosen % 16) as usize] != 0 {⏎            if loaded < SLOTS && !unload(hw, &mut saved, regs, loaded) { ¦         if chosen != loaded || saved.afresh[(chosen % 16) as usize] != 0 {⏎            if false && loaded < SLOTS && !unload(hw, &mut saved, regs, loaded) {
# And before the orders are looked at.
rv_vm ¦ turns-order-unkept ¦             if loaded < SLOTS && !unload(hw, &mut saved, regs, loaded) {⏎                return VMCS_FAILED;⏎            }⏎            loaded = SLOTS;⏎            take_over ¦             loaded = SLOTS;⏎            take_over
# A register of another place changes in the scheduler itself, after the choice.
rv_vm ¦ turns-serve-rip ¦         if chosen >= SLOTS {⏎            if !idle ¦         saved.fields[56] = saved.fields[5];⏎        if chosen >= SLOTS {⏎            if !idle
# One that did not load is not marked as if it had.
rv_vm ¦ turns-failed-load-marked ¦     if !restore(hw, saved, slot) {⏎        return false; ¦     if !restore(hw, saved, slot) {⏎        saved.afresh[slot as usize] = 0;⏎        return false;
# Registers of a machine that waits are changed while the next is chosen.
rv_vm ¦ hand-choose-snapshot ¦     if loaded < SLOTS && now < until && runnable(local, loaded) { ¦     saved.fields[56] = saved.fields[5];⏎    if loaded < SLOTS && now < until && runnable(local, loaded) {
# A timer that was never set rings.
rv_vm ¦ hand-zero-deadline ¦ if deadline != 0 && now >= deadline { ¦ if now >= deadline {
# The timer is set back without its interrupt.
rv_vm ¦ hand-timer-clear ¦     alarm(local, slot, now);⏎} ¦     alarm(local, slot, now);⏎    set_own(local, slot, OWN_DEADLINE, 0);⏎}
# The interrupts are looked for in another machine's words.
rv_vm ¦ hand-gather-mixed-up ¦     gather(hw, local, slot, vm, k);⏎    alarm(local, slot, now);⏎ ¦     gather(hw, local, slot, k, vm);⏎    alarm(local, slot, now);⏎
# They are taken from another processor's words.
rv_vm ¦ hand-gather-other ¦     gather(hw, local, slot, vm, k);⏎    alarm(local, slot, now);⏎ ¦     gather(hw, local, slot, vm, 0);⏎    alarm(local, slot, now);⏎
# An INIT is taken and forgotten; and a SIPI.
rv_vm ¦ hand-init-lost ¦     if k != 0 {⏎        set_own(local, slot, OWN_STARTED, 0); ¦     if false {⏎        set_own(local, slot, OWN_STARTED, 0);
# The same again, as said above the one before: sipi lost.
rv_vm ¦ hand-sipi-lost ¦     if own(local, slot, OWN_STARTED) == 0 {⏎        begin(hw, local, saved, slot, sipi % 0x100 + 0x100);⏎    } ¦
# A SIPI starts a processor anew that runs.
rv_vm ¦ hand-sipi-again ¦     if own(local, slot, OWN_STARTED) == 0 {⏎        begin( ¦     if own(local, slot, OWN_HALTED) == 0 {⏎        begin(
# A machine is said to have no Linux though there is one.
rv_vm ¦ hand-start-no-linux ¦     if hw_file_size(hw, 0) == 0 {⏎        return NO_LINUX; ¦     if hw_file_size(hw, 1) == 0 {⏎        return NO_LINUX;
# Only the first half of the machine's memory is cleared before Linux goes in.
rv_vm ¦ clear-half ¦ hw_vm_zero(hw, layout, base, size); ¦ hw_vm_zero(hw, layout, base, size / 2);
# A machine's first processor begins although Linux could not be loaded.
rv_vm ¦ clear-begin-first ¦         progress(hw, b"loading linux for vm", vm, true); ¦         begin(hw, local, saved, slot, 0);⏎        progress(hw, b"loading linux for vm", vm, true);

# ---- What the two reviews of the merge found: a request belongs to its ring as that was when it was taken, a volume's request
# to its machine's volume, a slot is free or waited for, connections end with their machine, and a USB drive's command is
# written where that drive has its own.

# A refused request ends in the ring that is there now, though it was taken from one that its driver reset since.
rv_vm ¦ gen-refuse-unchecked ¦     if rings == 0 || !ring_live(hw, turns, vm, DISK, anew) {⏎        return; ¦     if rings == 0 {⏎        return;
# A drive's answer ends in the disk's ring though that was reset while the drive was at it: the review's.
rv_vm ¦ gen-finish-unchecked ¦     if rings == 0 || !ring_live(hw, turns, vm, DISK, anew) {⏎        return 0; ¦     if rings == 0 {⏎        return 0;
# The same, and the reset is noticed, but not heeded.
rv_vm ¦ gen-finish-ignored ¦     if rings == 0 || !ring_live(hw, turns, vm, DISK, anew) {⏎        return 0; ¦     if rings == 0 || !ring_live(hw, turns, vm, DISK, anew) && status == 255 {⏎        return 0;
# The same for a frame that a machine sent.
rv_vm ¦ gen-sent-unchecked ¦     if !ring_live(hw, turns, vm, SENT, anew) { ¦     if !ring_live(hw, turns, vm, SENT, anew) && len > 4096 {
# The same for a frame that a machine got.
rv_vm ¦ gen-got-unchecked ¦     if !ring_live(hw, turns, vm, NET, anew) { ¦     if !ring_live(hw, turns, vm, NET, anew) && len > 4096 {
# Whether the ring for frames sent began anew is looked for at the one for frames got.
rv_vm ¦ gen-sent-other-ring ¦ ring_live(hw, turns, vm, SENT, anew) ¦ ring_live(hw, turns, vm, NET, anew)
# A ring that begins anew keeps its number, so that a request of the one before passes for one of this.
rv_vm ¦ gen-not-counted ¦         turns.anew[i as usize] = turns.anew[i as usize].wrapping_add(1);⏎ ¦ 
# When a ring begins anew, its first descriptor counts as asked for, though nothing was read there.
rv_vm ¦ gen-next-goes-on ¦     if came != 0 {⏎        return PLACES; ¦     if came != 0 {⏎        return 0;
# The slot does not say from which ring its request is.
rv_vm ¦ gen-not-recorded ¦     slots.anew[slot as usize] = request.anew; ¦     slots.anew[slot as usize] = 0;
# A request passes for one of the ring that is there when it ends.
rv_vm ¦ gen-finish-current ¦     let anew = slots.anew[slot as usize]; ¦     let anew = ring_age(turns, vm, DISK);
# A request that is taken does not say from which ring it is.
rv_vm ¦ gen-take-none ¦     let anew = ring_age(turns, vm, DISK); ¦     let anew: u64 = 0;
# Outside the proofs: a reset does not wait for the shell's processor while that takes a request for the firmware (processors take
# turns in no contract; tools/test-regress.sh sees it).
~rv_vm ¦ x-hold-take ¦             hold(hw, vm);⏎            let request = take(hw, layout, turns, base, size, vm, FIRMWARE); ¦             let request = take(hw, layout, turns, base, size, vm, FIRMWARE);
# Outside the proofs: nor while that takes one for a volume (the same, but no test has a volume there; the comment at `ring_reset`
# argues it).
~rv_vm ¦ x-hold-volume ¦     hold(hw, vm);⏎    let request = take(hw, layout, turns, base, size, vm, VOLUME_SLOT);⏎    let_go(hw, vm); ¦     let request = take(hw, layout, turns, base, size, vm, VOLUME_SLOT);⏎    let_go(hw, vm);
# Outside the proofs: nor while that ends one (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-hold-finish ¦         hold(hw, vm);⏎        finish( ¦         finish(
# Outside the proofs: nor while that takes a frame (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-hold-sent ¦     hold(hw, vm);⏎    let rings = ring_at(hw, vm, size, SENT); ¦     let rings = ring_at(hw, vm, size, SENT);
# Outside the proofs: nor while that gives one (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-hold-got ¦     hold(hw, vm);⏎    let rings = ring_at(hw, vm, size, NET); ¦     let rings = ring_at(hw, vm, size, NET);
# Outside the proofs: nor while that sends an interrupt that waited (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-hold-interrupt ¦             hold(hw, vm);⏎            if get(hw, vm, DISK + WAITS) != 0 { ¦             if get(hw, vm, DISK + WAITS) != 0 {
# Outside the proofs: a reset is over though the shell's processor may still be at the ring (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-reset-no-wait ¦     while get(hw, vm, VM_HELD) != 0 {}⏎    // Only now ¦     // Only now
# Outside the proofs: a reset does not wait again once no interrupt waits, though the shell's processor may have seen before that one did (the
# same, but no test has two processors meet just there; the comment in `ring_reset` argues it).
~rv_vm ¦ x-reset-no-second-wait ¦     put(hw, vm, ring + WAITS, 0);⏎    while get(hw, vm, VM_HELD) != 0 {}⏎} ¦     put(hw, vm, ring + WAITS, 0);⏎}
# Outside the proofs: a reset forgets only before it waits that an interrupt came, so the next driver may find one of the ring that was (what
# such a word has is in no contract; tools/test-regress.sh sees it).
~rv_vm ¦ x-reset-isr-before ¦             put(hw, vm, dev + CONFIG_VECTOR, 0xffff);⏎            ring_reset(hw, vm, dev);⏎            if dev == NET {⏎                ring_reset(hw, vm, SENT);⏎            }⏎            // Only now, as the end of a request that was under way may have set it until then.⏎            put(hw, vm, dev + ISR, 0); ¦             put(hw, vm, dev + ISR, 0);⏎            put(hw, vm, dev + CONFIG_VECTOR, 0xffff);⏎            ring_reset(hw, vm, dev);⏎            if dev == NET {⏎                ring_reset(hw, vm, SENT);⏎            }
# Outside the proofs: nor that one waits (the same; tools/test-regress.sh sees it).
~rv_vm ¦ x-reset-waits-before ¦     put(hw, vm, ring + VECTOR, 0xffff);⏎    hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 1);⏎    while get(hw, vm, VM_HELD) != 0 {}⏎    // Only now, as that processor may have left word of an interrupt until then. And it may have begun again and seen that⏎    // word just before: it finds no vector, but must do so before the next driver gives one.⏎    put(hw, vm, ring + WAITS, 0); ¦     put(hw, vm, ring + WAITS, 0);⏎    put(hw, vm, ring + VECTOR, 0xffff);⏎    hw_word_tell(hw, vcpu(vm, ring, RING_ANEW), 1);⏎    while get(hw, vm, VM_HELD) != 0 {}
# A read is for other bytes than its descriptors have together, which nothing is copied for yet: counted in whole sectors for each.
rv_vm ¦ read-length-rounded ¦             bytes += len; ¦             bytes += if what == COUNT { len / 512 * 512 } else { len };
# Or for one sector, whatever they have.
rv_vm ¦ read-length-one ¦     Request { kind: asked.kind + 1, slot, vm, sector: asked.sector, bytes, head, header, anew, busy: false } ¦     Request { kind: asked.kind + 1, slot, vm, sector: asked.sector, bytes: if asked.kind == 1 { bytes } else { 512 }, head, header, anew, busy: false }
# What a volume's request asked for is forgotten, so that its machine may get all of the buffer: the review's.
rv_vm ¦ volume-most-bytes ¦         disks.slots.done[VOLUME_SLOT as usize] = request.bytes; ¦         disks.slots.all[VOLUME_SLOT as usize] = MOST_BYTES;⏎        disks.slots.done[VOLUME_SLOT as usize] = MOST_BYTES;
# A machine's request is done on the next machine's volume: the review's.
rv_vm ¦ volume-other-vm ¦ serve_volume(disks, hw, vm, kind, ¦ serve_volume(disks, hw, (vm + 1) % 64, kind,
# A volume's request counts as done whatever became of it: the review's.
rv_vm ¦ volume-result-ignored ¦     let good = serve_volume(disks, hw, vm, kind, request.sector, request.bytes, at); ¦     let good = serve_volume(disks, hw, vm, kind, request.sector, request.bytes, at);⏎    let good = true;
# It is done from the first sector on.
rv_vm ¦ volume-other-sector ¦ kind, request.sector, request.bytes, at); ¦ kind, 0, request.bytes, at);
# Only half of it is done.
rv_vm ¦ volume-half ¦ kind, request.sector, request.bytes, at); ¦ kind, request.sector, request.bytes / 1024 * 512, at);
# A flush is done as a read of nothing.
rv_vm ¦ volume-flush-lost ¦     let kind = if request.kind == 1 { READ } else if request.kind == 2 { WRITE } else { FLUSH };⏎    if kind == WRITE { ¦     let kind = if request.kind == 1 { READ } else if request.kind == 2 { WRITE } else { READ };⏎    if kind == WRITE {
# The status is written to a descriptor that has room for nothing: the review's.
rv_vm ¦ way-status-no-room ¦ || !writes || len == 0 { ¦ || !writes {
# A hung drive's request is told of at the first descriptor: the review's.
rv_vm ¦ hung-other-head ¦     refuse(hw, layout, turns, base, size, vm, request.head, request.anew, 1); ¦     refuse(hw, layout, turns, base, size, vm, request.head % 1, request.anew, 1);
# So is one whose header is not in the machine's memory.
rv_vm ¦ refused-other-head-header ¦     if size < 16 || header > size - 16 {⏎        refuse(hw, layout, turns, base, size, vm, head, anew, 1); ¦     if size < 16 || header > size - 16 {⏎        refuse(hw, layout, turns, base, size, vm, head % 1, anew, 1);
# So is one of a kind that ratvisor does not know.
rv_vm ¦ refused-other-head-kind ¦ vm, head, anew, 2); ¦ vm, head % 1, anew, 2);
# So is one that is not within the disk.
rv_vm ¦ refused-other-head-size ¦ sectors - asked.sector {⏎        refuse(hw, layout, turns, base, size, vm, head, anew, 1); ¦ sectors - asked.sector {⏎        refuse(hw, layout, turns, base, size, vm, head % 1, anew, 1);
# A request ends, and its slot still says that a drive is at it: `Open` does not hold then.
rv_vm ¦ open-end-stays-busy ¦     slots.busy[slot as usize] = 0;⏎    let status = outcome(slots, slot, done); ¦     let status = outcome(slots, slot, done);
# A machine that stopped still waits for its request.
rv_vm ¦ open-stopped-waits ¦     } else {⏎        slots.waits[slot as usize] = 0;⏎    } ¦     } else {⏎        slots.waits[slot as usize] = 1;⏎    }
# An answer for a request that was given up is taken, and reported as none at all.
rv_nvme ¦ poll-given-up-hidden ¦         return 65 + slot; ¦         return 64;
# It is reported for the next slot.
rv_nvme ¦ poll-given-up-other ¦         return 65 + slot; ¦         return 65 + (slot + 1) % 32;
# A slot that is given to a drive does not say so: its drive's answer would pass for one of a request that was given up.
rv_nvme ¦ open-go-unasked ¦     slots.said[slot as usize] = SILENT;⏎    slots.busy[slot as usize] = 1; ¦     slots.said[slot as usize] = SILENT;
# Only half of a deleted machine's connections end.
rv_net ¦ cut-half ¦     while n < COUNT {⏎        if fours[n as usize].what / 0x400 % 64 == vm % 64 { ¦     while n < COUNT / 2 {⏎        if fours[n as usize].what / 0x400 % 64 == vm % 64 {
# Those over IPv4 stay.
rv_net ¦ cut-not-four ¦             fours[n as usize] = NO_TALK;⏎            hw_word_put(hw, CONNECTIONS + n, 0);⏎        }⏎        if sixes ¦             hw_word_put(hw, CONNECTIONS + n, 0);⏎        }⏎        if sixes
# Those over IPv6 stay.
rv_net ¦ cut-not-six ¦             sixes[n as usize] = NO_TALK_SIX;⏎            hw_word_put(hw, SIX_CONNECTIONS + n, 0); ¦             hw_word_put(hw, SIX_CONNECTIONS + n, 0);
# The other machines' connections over IPv4 end too.
rv_net ¦ cut-all-four ¦         if fours[n as usize].what / 0x400 % 64 == vm % 64 { ¦         if fours[n as usize].what / 0x400 % 64 <= 64 {
# Over IPv6 the next machine's end.
rv_net ¦ cut-other-six ¦         if sixes[n as usize].what / 0x400 % 64 == vm % 64 { ¦         if sixes[n as usize].what / 0x400 % 64 == (vm + 1) % 64 {
# A deleted machine's connections stay, and the next one with its number gets what comes for them: the review's.
rv_shell ¦ delete-keeps-connections ¦             disconnect(hw, fours, sixes, target);⏎ ¦ 
# The next machine's end.
rv_shell ¦ delete-cuts-other ¦             disconnect(hw, fours, sixes, target);⏎ ¦             disconnect(hw, fours, sixes, (target + 1) % 64);⏎
# They end though the machine was not deleted, as it runs.
rv_shell ¦ delete-failed-cuts ¦         shell.told = delete(hw, layout, &mut shell.vms, target);⏎ ¦         disconnect(hw, fours, sixes, target);⏎        shell.told = delete(hw, layout, &mut shell.vms, target);⏎
# The entry for a command goes in the ring of the USB drive in place 0.
rv_usb ¦ wrap-other-ring ¦     push_data(hw, board, device, OUTWARD, hw_buffer_at(hw) + at, 31, NORMAL); ¦     push_data(hw, board, 0, OUTWARD, hw_buffer_at(hw) + at, 31, NORMAL);
# It names the place where the USB drive in place 0 has its command.
rv_usb ¦ wrap-other-entry ¦     push_data(hw, board, device, OUTWARD, hw_buffer_at(hw) + at, 31, NORMAL); ¦     push_data(hw, board, device, OUTWARD, hw_buffer_at(hw) + WRAPS, 31, NORMAL);
# What the place for the disk's answer has before the command is not nothing, and may pass for the answer.
rv_usb ¦ wrap-answer-kept ¦     board_put(board, hw, at + 64, 0); ¦     board_put(board, hw, at + 64, 1);
# The command's last eight bytes are not written.
rv_usb ¦ wrap-word-lost ¦     board_put(board, hw, at + 24, carries[3]); ¦     board_put(board, hw, at + 24, 0);
# The entries for a command's data go in the rings of the USB drive in place 0.
rv_usb ¦ wrap-data-other-ring ¦         push_data(hw, board, device, way, at, this, ¦         push_data(hw, board, 0, way, at, this,
# The entry for a disk's answer goes in the ring of the USB drive in place 0.
rv_usb ¦ wrap-answer-other-ring ¦     push_data(hw, board, device, INWARD, at, 13, ¦     push_data(hw, board, 0, INWARD, at, 13,
# Nothing is written for a slot's request.
rv_usb ¦ wrap-not-given ¦     give(hw, &mut slots.board, bells, device, ask, slot, into);⏎ ¦ 
# A flush goes out as a command to write.
rv_usb ¦ wrap-flush-as-write ¦ &Ask { first: 0x35, second: 0, long: 10, len: 0, done: 0 } ¦ &Ask { first: 0x2a, second: 0, long: 10, len: 0, done: 0 }
# Which disk a machine has (G0a): a volume without a sector is a machine's.
rv_area ¦ select-empty-attached ¦     if sectors == 0 {⏎        return Outcome::Refused;⏎    }⏎ ¦ 
# A machine that is to have no disk gets its partition, and the other way round.
rv_area ¦ select-bare-inverted ¦ else if bare { NO_DISK } else { 0 }; ¦ else if bare { 0 } else { NO_DISK };
# It gets its partition once its volume is taken away.
rv_area ¦ select-detach-forgets ¦ if disks.bare[vm as usize] != 0 { NO_DISK } else { 0 }; ¦ if disks.bare[vm as usize] > 1 { NO_DISK } else { 0 };
# What was said of a number stays for the next machine that gets it.
rv_area ¦ select-bare-stale ¦     disks.bare[vm as usize] = if bare { 1 } else { 0 }; ¦     disks.bare[vm as usize] = if bare { 1 } else { disks.bare[vm as usize] };
# A machine that has a volume loses it for what is said of it without one.
rv_area ¦ select-settles-volume ¦ if disks.of[vm as usize] != 0 { disks.told[vm as usize] } else if bare ¦ if disks.of[vm as usize] > 128 { disks.told[vm as usize] } else if bare
# The word for no disk counts as so many sectors.
rv_area ¦ select-none-as-size ¦     } else if word <= MOST_SECTORS {⏎        word ¦     } else if word <= NO_DISK {⏎        word
# A machine without a disk is served from the partition for its number.
rv_area ¦ select-bare-ignored ¦ disks.of[vm as usize] == 0 && disks.bare[vm as usize] == 0 && ¦ disks.of[vm as usize] == 0 && disks.bare[vm as usize] <= 1 &&
# So is one that has a volume.
rv_area ¦ select-volume-ignored ¦ disks.of[vm as usize] == 0 && disks.bare[vm as usize] == 0 && ¦ disks.of[vm as usize] <= 128 && disks.bare[vm as usize] == 0 &&
# The word that is kept of a volume is of one sector more.
rv_area ¦ select-kept-other ¦     disks.told[vm as usize] = sectors; ¦     disks.told[vm as usize] = sectors + 1;
# Outside the proofs: what the other processors read is another word than the one that is kept (the words that they share are not
# part of the machine's state; tools/test-regress.sh sees it).
~rv_area ¦ x-select-word-other ¦     disks.told[vm as usize] = word;⏎    hw_word_put(hw, SIZES + vm, word);⏎}⏎⏎/// The machine that has volume ¦     disks.told[vm as usize] = word;⏎    hw_word_put(hw, SIZES + vm, 0);⏎}⏎⏎/// The machine that has volume
# The firmware is asked for the partition of a machine that has none.
rv_vm ¦ select-firmware-bare ¦ if has_partition(disks, hw, vm) && placed(hw, vm) >= PLACED && ¦ if disks.of[vm as usize] == 0 && placed(hw, vm) >= PLACED &&
# Outside the proofs: ratvisor's own drivers are (which machines they look at is in no contract; the request is within that partition).
~rv_vm ¦ x-select-drive-bare ¦ if has_partition(disks, hw, vm) && placed(hw, vm) < PLACED && ¦ if disks.of[vm as usize] == 0 && placed(hw, vm) < PLACED &&
# A machine that is made with a typed 0 gets the partition for its number: the old mistake.
rv_shell ¦ select-zero-omitted ¦ set_bare(disks, hw, number as u64, argc == 4); ¦ set_bare(disks, hw, number as u64, argc == 5);
# One that is made without a size gets none.
rv_shell ¦ select-omitted-bare ¦ set_bare(disks, hw, number as u64, argc == 4); ¦ set_bare(disks, hw, number as u64, argc >= 3);
# One with a root drive of a typed size falls back to the partition when that is taken away.
rv_shell ¦ select-root-falls-back ¦     set_bare(disks, hw, machine as u64, bare); ¦     set_bare(disks, hw, machine as u64, !bare);
# So does a clone.
rv_shell ¦ select-clone-falls-back ¦     set_bare(disks, hw, new as u64, true);⏎    give( ¦     set_bare(disks, hw, new as u64, false);⏎    give(
# What was said of a deleted machine stays.
rv_shell ¦ select-delete-stale ¦             set_bare(disks, hw, target, false);⏎ ¦ 
# A machine is cloned with an empty volume.
rv_shell ¦ select-empty-cloned ¦     if sectors == 0 {⏎        put_text(hw, b"not cloned: ¦     if sectors == 1 {⏎        put_text(hw, b"not cloned:
# ---- One job at a time, places, and what waits (ratvisor 0.2.0, G1) ----
# Wrong owner: what is said of a job counts although its machine is another one by now.
rv_shell ¦ job-wrong-owner ¦     if !same_owners(vms, job) {⏎        return false;⏎    }⏎ ¦ 
# Only the job's source is looked at.
rv_shell ¦ job-target-unlooked ¦ == job.source_owner) && owner_now(vms, job.target) == job.target_owner ¦ == job.source_owner)
# What is said of the job before counts for this one.
rv_shell ¦ job-other-generation ¦     if job.kind == 0 || report.generation != job.generation { ¦     if job.kind == 0 || report.generation > job.generation {
# Early publication: before all is copied.
rv_shell ¦ job-publishes-early ¦ && (job.done != job.all || next != PUBLISH) { ¦ && next != PUBLISH {
# Starved key: a step copies as much as it likes, and no key is read in the meantime.
rv_shell ¦ job-step-unbounded ¦ report.bytes == 0 || report.bytes > JOB_STEP || ¦ report.bytes == 0 ||
# More is copied than there is.
rv_shell ¦ job-copies-too-much ¦ job.done > job.all || report.bytes > job.all - job.done { ¦ job.done > job.all {
# Missed cleanup: a job that goes back is over before all is undone.
rv_shell ¦ job-end-without-undo ¦         if report.what != UNDONE { ¦         if report.what != UNDONE && report.what != PHASE_DONE {
# A job is cancelled after it may have been published.
rv_shell ¦ job-cancel-late ¦         if job.phase == 0 || job.phase >= PUBLISH { ¦         if job.phase == 0 || job.phase > PUBLISH {
# So is a blocked one.
rv_shell ¦ job-cancel-late-blocked ¦         if job.stuck == 0 || job.stuck >= PUBLISH { ¦         if job.stuck == 0 || job.stuck > PUBLISH {
# A cancelled job keeps its generation, so what was said before the cancel still counts.
rv_shell ¦ job-cancel-same-generation ¦     job.cancel = 1;⏎    job.generation += 1; ¦     job.cancel = 1;
# A second job is admitted.
rv_shell ¦ job-admits-second ¦     if job.kind != 0 || first_phase(kind) == 0 ¦     if first_phase(kind) == 0
# A blocked job goes on by any word for it.
rv_shell ¦ job-blocked-goes-on ¦         if report.what != ANSWERS_AGAIN || job.stuck == 0 ¦         if report.what == NOT_ANSWERED || job.stuck == 0
# A phase is skipped.
rv_shell ¦ job-phase-skipped ¦     } else if phase == 7 {⏎        8 ¦     } else if phase == 7 {⏎        9
# Boot with an active hold: a job does not keep the machine from being booted.
rv_shell ¦ job-boot-while-held ¦         || cmd == CMD_VM_JOB || cmd == CMD_VM_CANCEL⏎ ¦         || cmd == CMD_VM_JOB || cmd == CMD_VM_CANCEL || cmd == CMD_SYSTEM_BOOT⏎
# Nothing waits for a job.
rv_shell ¦ job-nothing-waits ¦         if held(hw, shell, disks) { ¦         if held(hw, shell, disks) && shell.job.kind == 0 {
# The stop of a machine that a blocked job holds is done, with no word that it is quiet.
rv_shell ¦ job-stop-not-quiet ¦         || cmd == CMD_VM_JOB || cmd == CMD_VM_CANCEL⏎ ¦         || cmd == CMD_VM_JOB || cmd == CMD_VM_CANCEL || cmd == CMD_VM_STOP⏎
# The machine that a job makes is not one of the job's.
rv_shell ¦ job-target-not-its ¦     vm < 64 && (vm + 1 == job.source || vm + 1 == job.target) ¦     vm < 64 && (vm + 1 == job.source || vm == job.target)
# The machine's console is shown while a job moves it.
rv_shell ¦ job-its-console ¦         if cmd != CMD_VM_CONSOLE || its { ¦         if cmd != CMD_VM_CONSOLE {
# While what the drive keeps is not settled, a machine is made.
rv_shell ¦ pending-create ¦ || cmd == CMD_STOR_READ || cmd == CMD_STOR_RECOVER ¦ || cmd == CMD_STOR_READ || cmd == CMD_VM_CREATE || cmd == CMD_STOR_RECOVER
# Outside the proofs: the other processors read of a job that is over that it still is (the words that they share are not
# part of the machine's state; tools/test-regress.sh sees it).
~rv_shell ¦ x-job-end-unposted ¦             post_job(hw, &shell.job);⏎            shell.posted = false; ¦             shell.posted = false;
# A cold copy whose publication the drive did not answer counts as published.
rv_shell ¦ job-lost-is-published ¦         Outcome::Failed => LOST_DRIVE,⏎        _ => NOT_TAKEN, ¦         Outcome::Failed => WENT,⏎        _ => NOT_TAKEN,
# What is pending counts as settled, and the drive did not answer.
rv_shell ¦ job-lost-is-recovered ¦         Outcome::Failed => LOST_DRIVE,⏎        _ => NOT_OVER, ¦         Outcome::Failed => WENT,⏎        _ => NOT_OVER,
# A new machine from an image gets a disk without the image's contents: nothing is copied, and the job says that it went.
rv_shell ¦ job-copy-not-made ¦             let went = fill_target(hw, disks, 0, plan.from); ¦             let went = fill_target(hw, disks, 0, VOLUMES);
# Outside the proofs: a cold copy that goes back leaves on the drive that something is pending. tools/test-regress.sh sees it.
~rv_shell ¦ job-undo-forgotten ¦         if job.kind == JOB_UPGRADE {⏎            return UNDONE; ¦         if true {⏎            return UNDONE;
# Outside the proofs: the drive was away while something was made, and it goes on as if that were known. tools/test-regress.sh sees it.
~rv_shell ¦ job-away-goes-on ¦         if job.stuck < PUBLISH {⏎            // How far ¦         if false {⏎            // How far
# Outside the proofs: what became of a job is said in the middle of a machine's console. tools/test-regress.sh sees it.
~rv_shell ¦ job-told-in-console ¦         if shell.task.over && shell.attached >= NONE { ¦         if shell.task.over && shell.attached <= NONE {
# Outside the proofs: a job that nothing does goes on at once, over and over (that it blocks is the answer of this build only, and
# how often it is asked is in no contract; tools/test-regress.sh sees it).
~rv_shell ¦ x-job-asks-again ¦ moved && what != NOT_ANSWERED ¦ moved || what == NOT_ANSWERED
# Outside the proofs: stale terminal, a new machine's console shows what the one before with its number had sent (devices;
# tools/test-regress.sh sees it).
~rv_shell ¦ x-stale-terminal ¦             forget(hw, number as u64);⏎ ¦ 
# A machine gets a place that is another one's.
rv_shell ¦ place-not-free ¦     let mut found = is_free(vms, place, size);⏎    let mut i: usize = 0; ¦     let mut found = place != 0;⏎    let mut i: usize = 0;
# A machine that has no place counts as one at 0, so nothing is free there.
rv_shell ¦ place-of-unplaced ¦         if vms.state[i] != ABSENT && vms.base[i] != 0 {⏎            place = ¦         if vms.state[i] != ABSENT {⏎            place =
# A machine without a place is started where its number would say.
rv_shell ¦ place-start-without ¦     let place = find_room(vms, vms.size[slot]);⏎    if place == 0 {⏎        return false; ¦     let place = find_room(vms, vms.size[slot]);⏎    if place == 0 {⏎        return true;
# The number of a deleted machine is the same owner's as before.
rv_shell ¦ owner-delete-same ¦     vms.name_hi[number] = 0;⏎    vms.owner[number] = next_owner(vms.owner[number]); ¦     vms.name_hi[number] = 0;
# So is that of one that is started or stopped.
rv_shell ¦ owner-mark-same ¦     vms.state[number] = state;⏎    vms.owner[number] = next_owner(vms.owner[number]); ¦     vms.state[number] = state;
# An owner's number starts again from 0.
rv_shell ¦ owner-wraps ¦     if owner == LAST_OWNER { owner } else ¦     if owner == LAST_OWNER { 0 } else
# `vm clone` without `cold` copies the disk of a machine that runs, and says that it cloned it: the check never sees one run.
rv_shell ¦ clone-running-cold ¦ {⏎    vm < 64 && vms.state[vm as usize] == RUNNING⏎}⏎⏎/// Whether the machine that ¦ {⏎    vm < 64 && vms.state[vm as usize] > RUNNING⏎}⏎⏎/// Whether the machine that
# Dropped firmware reply: what became of a machine's disk request is lost if the USB controller goes back in that turn.
ratvisor ¦ reply-dropped ¦             keep_reply(owed, regs.rdx);⏎ ¦ 
# It is said twice.
ratvisor ¦ reply-said-twice ¦     let had = *owed;⏎    *owed = 0; ¦     let had = *owed;
# An older answer hides the one that came now.
ratvisor ¦ reply-old-first ¦     if now != 0 { now } else { had } ¦     if had != 0 { had } else { now }
# Outside the proofs: the disks hear only what came with this call, not what was kept (what a call is given is in no contract of `handle`;
# tools/test-regress.sh sees it).
~ratvisor ¦ x-reply-not-passed ¦ disk_step(hw, layout, turns, disks, became); ¦ disk_step(hw, layout, turns, disks, regs.rdx);
# ---- The network card has a role, and stops for certain or not at all (P1) ----
# A frame for a switch may be of any length.
rv_nic ¦ nic-wide-any-length ¦     len >= 14 && (len <= 1514 || tagged && len <= 1518) ¦     len >= 14
# More than 1514 bytes pass without a tag.
rv_nic ¦ nic-wide-untagged ¦ || tagged && len <= 1518) ¦ || len <= 1518)
# Any card that ratvisor drives may serve a switch.
rv_nic ¦ nic-any-card ¦     role == NAT || role <= TRUNK && profile == BRIDGES ¦     role <= TRUNK
# It is the I226 that may, not the 82576.
rv_nic ¦ nic-other-card ¦ const BRIDGES: u64 = 0x10c9_8086; ¦ const BRIDGES: u64 = 0x125c_8086;
# A role that there is not is given.
rv_nic ¦ nic-role-past ¦ role == NAT || role <= TRUNK && profile ¦ role == NAT || profile
# A frame that was received with an error is a good one.
rv_nic ¦ nic-damaged-taken ¦  && !bit(state, 28) && !bit(state, 31); ¦  && !bit(state, 28);
# The last part of a frame that was too long is a frame.
rv_nic ¦ nic-rest-taken ¦     bit(state, 1) && !bit(next, 6) && clean ¦     bit(state, 1) && clean
# The first part of one is.
rv_nic ¦ nic-part-taken ¦     bit(state, 1) && !bit(next, 6) && clean ¦     !bit(next, 6) && clean
# The card is asked to add a tag of its own.
rv_nic ¦ nic-asks-tag ¦ 0x2b30_0000 + len + len ¦ 0x6b30_0000 + len + len
# The checksum is not added to what is sent.
rv_nic ¦ nic-no-checksum ¦ 0x2b30_0000 + len + len ¦ 0x2930_0000 + len + len
# A place that is lent again still says that a frame came.
rv_nic ¦ nic-lent-as-done ¦     hw_buffer_put64(hw, TAKES + place * 16 + 8, 0); ¦     hw_buffer_put64(hw, TAKES + place * 16 + 8, 1);
# The role runs into the state.
rv_nic ¦ nic-role-lost ¦     state + role * 256 + generation * 0x1_0000 ¦     state + role * 128 + generation * 0x1_0000
# The generation runs into the role.
rv_nic ¦ nic-generation-lost ¦     state + role * 256 + generation * 0x1_0000 ¦     state + role * 256 + generation * 0x100
# Outside the proofs (devices): a stop goes by the reset alone, as in 0.1. The compiled driver's test refuses it.
~rv_nic ¦ nic-stop-believed ¦     takes_none && sends_none && reaches_none && over ¦     over
# Outside the proofs (devices): it goes by the master's status alone. The compiled driver's test refuses it.
~rv_nic ¦ nic-stop-by-status ¦     takes_none && sends_none && reaches_none && over ¦     reaches_none
# Outside the proofs (devices): the rings are not told to be off. The compiled driver's test refuses it.
~rv_nic ¦ nic-rings-left-on ¦     hw_nic_put(hw, TAKE_RING + RING_CONTROL, 0);⏎    hw_nic_put(hw, SEND_RING + RING_CONTROL, 0);⏎ ¦
# Outside the proofs (devices): a card that did not stop is used again. The compiled driver's test refuses it.
~rv_nic ¦ nic-dead-used-again ¦     if word % 256 == DEAD || generation ¦     if generation
# Outside the proofs (devices): the change of a role goes on though the card did not stop. The compiled driver's test refuses it.
~rv_nic ¦ nic-reuse-after-timeout ¦     if !reset(hw) {⏎        return false;⏎    }⏎    if !start ¦     reset(hw);⏎    if !start
# Outside the proofs (devices): foreign frames are not asked for. The compiled driver's test refuses it.
~rv_nic ¦ nic-no-foreign ¦         hw_nic_put(hw, RCTL, 0x0400_801a); ¦         hw_nic_put(hw, RCTL, 0x0400_8012);
# Outside the proofs (devices): nobody looks whether the filter holds. The compiled driver's test refuses it.
~rv_nic ¦ nic-filter-believed ¦     role == NAT || runs(hw, role)⏎} ¦     true⏎}
# Outside the proofs (devices): a frame whose tag was taken out is given on. The compiled driver's test refuses it.
~rv_nic ¦ nic-stripped-taken ¦ whole(state, next) && !bit(state, 3) && fits ¦ whole(state, next) && fits
# Outside the proofs (devices): NAT takes the last part of a long frame. The compiled driver's test refuses it.
~rv_nic ¦ nic-nat-rest-taken ¦         let good = good && whole(state, next);⏎ ¦
# Outside the proofs (devices): it is forgotten that a frame goes on in the next buffer. The compiled driver's test refuses it.
~rv_nic ¦ nic-rest-forgotten ¦ (place + 1) % PLACES + if more { PLACES } else { 0 } ¦ (place + 1) % PLACES
# Outside the proofs (devices): who had the card before its role changed still sends. The compiled driver's test refuses it.
~rv_nic ¦ nic-stale-generation ¦  && word / 0x1_0000 == generation⏎ ¦ ⏎
# Outside the proofs (devices): a switch's frames pass while the card is NAT's. The compiled driver's test refuses it.
~rv_nic ¦ nic-wide-as-nat ¦     word % 256 == WORKS && word / 256 % 256 != NAT && word ¦     word % 256 == WORKS && word
# Outside the proofs (devices): NAT's frames pass while the card serves a switch. The compiled driver's test refuses it.
~rv_nic ¦ nic-nat-as-wide ¦     hw_word_get(hw, STATE) % 0x1_0000 == WORKS ¦     hw_word_get(hw, STATE) % 256 == WORKS
# Outside the proofs (devices): the role is said to be there before the card has it. The compiled driver's test refuses it.
~rv_nic ¦ nic-early-role ¦     hw_word_put(hw, STATE, state_word(DEAD, NAT, generation + 1));⏎    if ¦     hw_word_put(hw, STATE, state_word(WORKS, role, generation + 1));⏎    if
# Outside the proofs (devices): the firmware's card is said to have stopped, whatever it said. The compiled driver's test refuses it.
~rv_nic ¦ nic-stop-says-yes ¦     hw_word_put(hw, STATE, state_word(DEAD, NAT, next));⏎    if !reset(hw) {⏎        return false; ¦     hw_word_put(hw, STATE, state_word(DEAD, NAT, next));⏎    if !reset(hw) {⏎        return true;

# ---- Switches between machines, and who has a private network (N1) ----
# The same VLAN number at another switch counts as the same segment.
rv_switch ¦ switch-any-switch ¦ (p.mode == ACCESS || p.mode == TRUNK) && switch != 0 && p.switch == switch && listed(p, vlan) ¦ (p.mode == ACCESS || p.mode == TRUNK) && switch != 0 && p.switch != 0 && listed(p, vlan)
# Every VLAN of a switch is one segment.
rv_switch ¦ switch-any-vlan ¦ && p.switch == switch && listed(p, vlan) ¦ && p.switch == switch && listed(p, p.vlans[0])
# A port that is unplugged is still in its segment.
rv_switch ¦ switch-unplugged-joined ¦ (p.mode == ACCESS || p.mode == TRUNK) && switch != 0 ¦ (p.mode == UNPLUGGED || p.mode == ACCESS || p.mode == TRUNK) && switch != 0
# The VLANs after the port's count, which are not its own, are let through too.
rv_switch ¦ switch-count-ignored ¦ if i < p.count && p.vlans[i as usize] == vlan { ¦ if i < 8 && p.vlans[i as usize] == vlan {
# The tag's priority bits are taken as part of the VLAN.
rv_switch ¦ switch-vlan-with-priority ¦ if p.mode == TRUNK { two(f, 14) % 4096 } else ¦ if p.mode == TRUNK { two(f, 14) % 8192 } else
# A machine may send from an address that is not its card's.
rv_switch ¦ switch-any-source ¦ if from < 64 { mac == p.mac } else ¦ if from < 64 { mac != 0 } else
# The address of the receiver is looked at in place of the sender's.
rv_switch ¦ switch-source-is-to ¦ if !sender(graph, from, &p, card(f, 6)) { ¦ if !sender(graph, from, &p, card(f, 0)) {
# From outside, a frame may have the address of a machine here.
rv_switch ¦ switch-outside-as-machine ¦ !known(graph, mac) && mac != ROUTER && mac != p.mac ¦ mac != ROUTER && mac != p.mac
# An access port may send a tag, and so choose its VLAN for whoever reads it.
rv_switch ¦ switch-access-tagged ¦         if tag_type(kind) {⏎            return WRONG_TAG;⏎        }⏎        if f.len > UNTAGGED { ¦         if kind == 0x88a8 {⏎            return WRONG_TAG;⏎        }⏎        if f.len > UNTAGGED {
# A second tag behind a trunk's first is let through.
rv_switch ¦ switch-stacked-tag ¦ if tag_type(two(f, 16)) { ¦ if tag_type(two(f, 12)) && kind != 0x8100 {
# A provider's tag is no tag.
rv_switch ¦ switch-provider-tag ¦ kind == 0x8100 || kind == 0x88a8 || ¦ kind == 0x8100 ||
# A trunk may send without a tag.
rv_switch ¦ switch-trunk-untagged ¦ if kind != 0x8100 { ¦ if tag_type(kind) && kind != 0x8100 {
# An access port may send 1515 to 1518 bytes without a tag.
rv_switch ¦ switch-untagged-1518 ¦ if f.len > UNTAGGED { ¦ if f.len > TAGGED {
# A trunk's frame of 14 to 17 bytes, whose tag is cut, is let through.
rv_switch ¦ switch-cut-tag ¦ if f.len < 18 { ¦ if f.len < 14 {
# The sender gets its own frame back.
rv_switch ¦ switch-back-to-sender ¦ if vm != from && (all || q.mac == to) ¦ if vm != UPLINK && (all || q.mac == to)
# A frame for one card goes to the whole segment.
rv_switch ¦ switch-all-get-it ¦ (all || q.mac == to) && joined(&q ¦ (all || q.mac != to) && joined(&q
# A frame for all goes to nobody.
rv_switch ¦ switch-no-flood ¦ if vm != from && (all || q.mac == to) ¦ if vm != from && q.mac == to
# The last machine is never asked.
rv_switch ¦ switch-last-machine ¦     let mut vm: u64 = 0;⏎    while vm < 64 {⏎        let q = graph.ports[vm as usize]; ¦     let mut vm: u64 = 0;⏎    while vm < 63 {⏎        let q = graph.ports[vm as usize];
# The verdict tells the neighbour of who should get it.
rv_switch ¦ switch-neighbour ¦ machines = machines | 1 << vm; ¦ machines = machines | 1 << (vm ^ 1);
# An access port gets the tag.
rv_switch ¦ switch-tag-to-access ¦             if q.mode == TRUNK {⏎                tagged = tagged | 1 << vm; ¦             if q.mode == ACCESS {⏎                tagged = tagged | 1 << vm;
# A frame between two machines leaves by the uplink too.
rv_switch ¦ switch-uplink-gets-local ¦ let uplink = from < 64 && (all || !ours) && joined ¦ let uplink = from < 64 && joined
# The uplink gets the frames of a segment that it is not in.
rv_switch ¦ switch-uplink-any ¦ (all || !ours) && joined(&graph.uplink, switch, vlan); ¦ (all || !ours) && graph.uplink.switch == switch;
# The tag that is taken out leaves its length.
rv_switch ¦ switch-tag-length-kept ¦ { f.len - 4 } } else { f.len }; ¦ { f.len } } else { f.len };
# The bytes after a tag that is taken out are read two too early.
rv_switch ¦ switch-tag-half-out ¦ if had && plain >= 12 { plain + 4 } ¦ if had && plain >= 12 { plain + 2 }
# The tag that is put in is a provider's.
rv_switch ¦ switch-tag-kind ¦ if i == 12 { 0x81 } else ¦ if i == 12 { 0x88 } else
# The upper bits of the VLAN are lost.
rv_switch ¦ switch-tag-vlan-low ¦ { vlan / 256 % 16 } else { vlan % 256 }; ¦ { 0 } else { vlan % 256 };
# The private path takes a frame from another card.
rv_switch ¦ switch-private-source ¦ && len <= UNTAGGED && from == mac && ¦ && len <= UNTAGGED && from != 0 &&
# The private path takes 1515 to 1518 bytes.
rv_switch ¦ switch-private-long ¦ len >= 14 && len <= UNTAGGED ¦ len >= 14 && len <= TAGGED

# The frame is read out of the card's own memory again for the second kind of receiver: its tag comes from the other pass.
rv_net ¦ wires-both-tagged ¦     render(hw, f, had, tagged, v.vlan, len); ¦     render(hw, f, had, true, v.vlan, len);
# The frame goes on as if it had come without a tag.
rv_net ¦ wires-tag-kept ¦ { graph.ports[from as usize].mode == TRUNK } ¦ { graph.ports[from as usize].mode == PRIVATE }
# Who gets a tag and who does not is mixed up.
rv_net ¦ wires-tag-mixed ¦ && (v.tagged >> vm & 1 != 0) == tagged && lets_in ¦ && (v.tagged >> vm & 1 == 0) == tagged && lets_in
# All that the pass is for get it, whoever the verdict says.
rv_net ¦ wires-to-all ¦ if v.machines >> vm & 1 != 0 && ( ¦ if v.machines != 0 && (
# The frame goes to the neighbour of who should get it.
rv_net ¦ wires-to-neighbour ¦ if net_give_wide(hw, layout, turns, vm, FROM_INSIDE, len) >= 64 { ¦ if net_give_wide(hw, layout, turns, vm ^ 1, FROM_INSIDE, len) >= 64 {
# What an earlier frame left in the other window goes out.
rv_net ¦ wires-other-window ¦ if net_give_wide(hw, layout, turns, vm, FROM_INSIDE, len) >= 64 { ¦ if net_give_wide(hw, layout, turns, vm, FROM_OUTSIDE, len) >= 64 {
# The tag's four bytes are not counted, so the last four are lost.
rv_net ¦ wires-short ¦ if net_give_wide(hw, layout, turns, vm, FROM_INSIDE, len) >= 64 { ¦ if net_give_wide(hw, layout, turns, vm, FROM_INSIDE, f.len) >= 64 {
# The first bytes are put again, without the last.
rv_net ¦ wires-render-short ¦     while i < len {⏎        put8(hw, FROM_INSIDE + FRAME + i, byte_as ¦     while i + 1 < len {⏎        put8(hw, FROM_INSIDE + FRAME + i, byte_as
# What breaks a rule is only counted, and goes on.
rv_net ¦ wires-refused-goes-on ¦                     count(wires, vm * 2);⏎                    return nothing(true);⏎                }⏎                // The router ¦                     count(wires, vm * 2);⏎                }⏎                // The router
# The verdict is asked for machine 0's port.
rv_net ¦ wires-verdict-of-0 ¦ let v = verdict(&wires.graph, vm, &f); ¦ let v = verdict(&wires.graph, 0, &f);
# Outside the proofs. Whether a machine is at a switch is asked of machine 0's port when frames are taken. Frames are lost, and nobody gets
# one that is not for it; `private` and `beside` of tools/net-switch.py see it.
~rv_net ¦ wires-taken-as-0 ¦ (wires.graph.ports[vm as usize].mode != PRIVATE || stage == SHUT) && !(still ¦ (wires.graph.ports[0].mode != PRIVATE || stage == SHUT) && !(still
# Whether a machine still has the private network of 0.1 is asked of machine 0's port.
rv_net ¦ wires-private-as-0 ¦         if wires.graph.ports[vm as usize].mode != PRIVATE {⏎            let g = ¦         if wires.graph.ports[0].mode != PRIVATE {⏎            let g =
# The shut machines' mask is asked for machine 0.
rv_net ¦ wires-shut-of-0 ¦ ways.shut >> vm % 64 & 1 != 0 ¦ ways.shut >> 0 & 1 != 0
# A shut machine is told of the network's addresses.
rv_net ¦ wires-tell-shut ¦         if !elsewhere(ways, vm) {⏎            tell( ¦         if !elsewhere(ways, 0) {⏎            tell(
# A shut machine's connection still brings frames in.
rv_net ¦ wires-talk-to-quiet ¦     shut(ways, vm) || is_new(ways, vm) ¦     is_new(ways, vm)
# The gate is not bound to the port's generation.
rv_net ¦ gate-any-binding ¦ && g.binding == wires.graph.ports[(vm % 64) as usize].binding { ¦ && g.binding <= g.binding {
# A gate is opened by whoever asks, also one that was shut.
rv_net ¦ gate-settle-shut ¦ if stage_of(hw, wires, vm) != FRESH { ¦ if stage_of(hw, wires, vm) == OPEN {
# The gate of machine 0 is set for all.
rv_net ¦ gate-admit-0 ¦     wires.gates[(vm % 64) as usize] = Gate { stage: ¦     wires.gates[0] = Gate { stage:
# Who leaves keeps its gate.
rv_net ¦ gate-leave-open ¦     wires.gates[(vm % 64) as usize].stage = SHUT;⏎    disconnect( ¦     wires.gates[(vm % 64) as usize].stage = OPEN;⏎    disconnect(
# Who leaves keeps its address on the network outside.
rv_net ¦ gate-leave-place ¦     lease.six.places[(vm % 64) as usize] = 0;⏎} ¦     lease.six.places[0] = 0;⏎}
# A graph without switches says that all are unplugged.
rv_net ¦ wires-none-unplugged ¦         graph.ports[vm as usize].mac = turned(card_mac(vm)); ¦         graph.ports[vm as usize].mode = 1;⏎        graph.ports[vm as usize].mac = turned(card_mac(vm));
# Outside the proofs: the generation of a place's owner is in memory shared with others, of which nothing is known.
# net-switch.py's "clone" and "shut" see it.
~rv_net ¦ gate-any-owner ¦ if g.owner == hw_word_get(hw, owner_at(vm, OWNER_GENERATION)) && g.binding ¦ if g.owner <= g.owner && g.binding
# What a fresh machine introduces itself by is looked for as another machine's: `Introduced` in the step's theorem (`Switched`) says whose it is.
# net-switch.py's "clone" and vm-clone.py see it too.
rv_net ¦ gate-fresh-sends-all ¦ !introduces(&wires.graph, vm, &f, &v) { ¦ !introduces(&wires.graph, (vm + 1) % 64, &f, &v) {

# ---- Who a machine's guest is (C1's leaf, H1's rows) ----
# An answer to any challenge counts.
rv_vm ¦ identity-stale-challenge ¦ && answer % 0x1000_0000 == challenge ¦ && answer % 0x1000_0000 != 0
# A guest that was only asked says that it is done.
rv_vm ¦ identity-done-when-asked ¦ (status == 2 && operation == 1 || ¦ (status == 2 && operation <= 2 ||
# A guest's word that it failed is not taken.
rv_vm ¦ identity-failure-refused ¦ && operation >= 2 && operation <= 4) ¦ && operation >= 2 && operation <= 3)
# A late answer to the question before counts for this one (tools/test-regress.sh sees it, too).
rv_vm ¦ identity-late-answer ¦ if answer_fits(status, challenge, answer) { answer / 0x1000_0000 } else { 0 } ¦ answer / 0x1000_0000 % 4
# Outside the proofs: each machine is told that its slot is 0 (no contract says what the leaf holds; tools/test-regress.sh sees it).
~rv_vm ¦ identity-other-slot ¦ return if subleaf == 1 { vm % 64 } else { 0 }; ¦ return if subleaf == 1 { 0 } else { 0 };

# ---- An area of 0.2.0: records, banks and recovery (D1) ----
# The selector is written before the bank that it names: a crash between the two leaves an area without an inventory.
rv_volumes ¦ inv-publish-selector-first ¦     if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎ ¦     if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎    if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎
# A publication goes over the bank that the selector names.
rv_volumes ¦ inv-publish-same-bank ¦ &Order { at: bank_at(next.generation), words: bank } ¦ &Order { at: bank_at(seal.generation), words: bank }
# In one generation the selector is written before the bank, and nothing goes on after that.
rv_volumes ¦ inv-publish-stuck ¦     if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎ ¦     if seal.generation == 7 {⏎        let _written = disk.write(&Order { at: 1, words: &selector });⏎        loop {}⏎    }⏎    if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎
# In one generation the bank that the selector names is written over, and nothing goes on after that.
rv_volumes ¦ inv-publish-bank-stuck ¦     if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎ ¦     if seal.generation == 7 {⏎        let _written = disk.write(&Order { at: bank_at(seal.generation), words: bank });⏎        loop {}⏎    }⏎    if !disk.flush() {⏎        return Outcome::Failed;⏎    }⏎    if !disk.write(&Order { at: bank_at(next.generation), words: bank }) {⏎        return Outcome::Failed;⏎    }⏎
# A bank of any generation is published as the next one.
rv_volumes ¦ inv-publish-not-next ¦ bank[2] != seal.area || bank[3] != seal.generation + 1 ¦ bank[2] != seal.area
# A bank whose sum is not the one in the selector is taken.
rv_volumes ¦ inv-select-half-bank ¦ bank[3] != found.generation || sum != found.sum ¦ bank[3] != found.generation
# A bank of another area is taken.
rv_volumes ¦ inv-select-any-area ¦ || bank[2] != area || bank[3] != found.generation ¦ || bank[3] != found.generation
# A selector that is damaged is taken for the empty one.
rv_volumes ¦ inv-select-unsealed ¦     if !same_words(&chooses, &selector) {⏎        return Choice::Bad; ¦     if !same_words(&chooses, &selector) {⏎        *seal = found;⏎        return Choice::Empty;
# The upgrade writes the header before the selector: a crash between the two leaves an area of 0.2 without a selector.
rv_volumes ¦ inv-upgrade-header-first ¦     let header = header_words(chunks, area);⏎    if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, 0, &header) {⏎        return Outcome::Failed;⏎    }⏎ ¦     let header = header_words(chunks, area);⏎    if !commit(disk, 0, &header) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎
# With seven chunks the upgrade writes the header first, before the selector and once more after it.
rv_volumes ¦ inv-upgrade-header-stuck ¦     let header = header_words(chunks, area);⏎    if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, 0, &header) {⏎        return Outcome::Failed;⏎    }⏎ ¦     let header = header_words(chunks, area);⏎    if chunks == 7 {⏎        let _written = disk.write(&Order { at: 0, words: &header });⏎    }⏎    if !commit(disk, 1, &selector) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, 0, &header) {⏎        return Outcome::Failed;⏎    }⏎
# The upgrade does not see what the first word of sector 1 has, and writes over it.
rv_volumes ¦ inv-upgrade-over ¦     if !no_more(&chooses, 0) && !same_words(&chooses, &selector) { ¦     if !no_more(&chooses, 1) && !same_words(&chooses, &selector) {
# The upgrade does not see a word in a record that 0.1 left free.
rv_volumes ¦ inv-upgrade-unknown ¦         if record[0] == VOLUME && !no_more(&record, 4) { ¦         if record[0] == VOLUME && !no_more(&record, 5) {
# Two rows may have the same volume.
rv_volumes ¦ inv-good-two-owners ¦ && once(bank) && alone(bank) ¦ && once(bank)
# Two rows may have the same ID.
rv_volumes ¦ inv-good-two-ids ¦ && once(bank) && alone(bank) ¦ && alone(bank)
# A row may refer to a volume that a pending operation makes or removes.
rv_volumes ¦ inv-alone-not-targets ¦             if its != 0 && refers(bank, j) == its { ¦             if its != 0 && j < TARGETS && refers(bank, j) == its {
# The second to the fourth target need not be what the inventory says.
rv_volumes ¦ inv-fits-absent ¦             if k < TARGETS {⏎                return Fit::Wrong; ¦             if k < 1 {⏎                return Fit::Wrong;
# The fourth target of a CLEAN is not looked at when that ends.
rv_volumes ¦ inv-settles-early ¦     while i < 4 {⏎        let ends = old[12] ¦     while i < 3 {⏎        let ends = old[12]
# A volume that a BUILD made need not be there when that ends.
rv_volumes ¦ inv-settles-there ¦ (begins || old[12] != BUILD || who(new, mark - 1) >= TARGETS) ¦ (begins || old[12] == BUILD && who(new, mark - 1) >= TARGETS)
# The next ID may get smaller, and so an ID may be given again.
rv_volumes ¦ inv-follows-id-back ¦     if new[4] < old[4] {⏎        return false;⏎    }⏎ ¦ 
# A volume is made with another record than the one asked for.
rv_volumes ¦ inv-make-any-record ¦     if !commit(disk, TABLE + vol, record) { ¦     if !commit(disk, TABLE + vol, &words) {
# A volume's record is written before its map is cleared.
rv_volumes ¦ inv-make-record-first ¦     if !clear(disk, MAPS + vol * MAP_SECTORS, MAP_SECTORS, buffer) {⏎        return Outcome::Failed;⏎    }⏎    if !commit(disk, TABLE + vol, record) { ¦     if !commit(disk, TABLE + vol, record) {⏎        return Outcome::Failed;⏎    }⏎    if !clear(disk, MAPS + vol * MAP_SECTORS, MAP_SECTORS, buffer) {
# A bank with a sound sum is taken whatever it says.
rv_area ¦ inv-look-any-graph ¦         return BAD_GRAPH; ¦         return OPEN;
# An area with a damaged selector or bank is mounted with an empty inventory.
rv_area ¦ inv-look-empty-for-bad ¦         Choice::Bad => return DAMAGED, ¦         Choice::Bad => first_bank(graph, seal.area),
# After a failure any area is taken for the one before.
rv_area ¦ inv-select-any-medium ¦     if !expected(volumes.seal, seal, volumes.doubt, volumes.maybe) { ¦     if false && !expected(volumes.seal, seal, volumes.doubt, volumes.maybe) {
# After a publication that failed, any next generation is taken for that one.
rv_area ¦ inv-expected-later ¦ found.generation - 1 == known.generation && found.sum == maybe ¦ found.generation - 1 == known.generation
# An area with an inventory can be used by volume numbers.
rv_area ¦ inv-select-usable ¦     volumes.doubt = false;⏎    volumes.mounted = true; ¦     volumes.doubt = false;⏎    volumes.usable = true;⏎    volumes.mounted = true;
# The area stays open after a publication that failed.
rv_area ¦ inv-commit-stays-open ¦             volumes.maybe = crc(&volumes.work.draft);⏎            volumes.mounted = false; ¦             volumes.maybe = crc(&volumes.work.draft);
# What the volumes say against a draft does not stop its publication.
rv_area ¦ inv-publish-unready ¦     match ready(volumes, hw, slots) {⏎        Fit::Right => {}⏎        Fit::Wrong => return Outcome::Refused, ¦     match ready(volumes, hw, slots) {⏎        Fit::Right => {}⏎        Fit::Wrong => {}
# A draft is published without a look at what it says.
rv_area ¦ inv-publish-ungood ¦     if !good(&volumes.work.draft, volumes.seal.area, volumes.seal.generation + 1) || !follows( ¦     if !follows(
# The inventory that is there is said to be published, and not the draft that is written.
rv_area ¦ inv-publish-said-other ¦ PUBLISH, volumes.seal.area, volumes.seal.generation, &volumes.work.draft ¦ PUBLISH, volumes.seal.area, volumes.seal.generation, &volumes.work.graph
# The volume after the target of a CLEAN is removed.
rv_area ¦ inv-clean-another ¦     match take_away(volumes, hw, slots, vol, &its) { ¦     match take_away(volumes, hw, slots, (vol + 1) % VOLUMES, &its) {
# A target with another record than the inventory's is removed all the same.
rv_area ¦ inv-clean-any-record ¦             volumes.closed = BAD_VOLUMES;⏎            return Outcome::Refused;⏎        }⏎        Choice::Found => {} ¦             volumes.closed = BAD_VOLUMES;⏎        }⏎        Choice::Found => {}
# Before the last volume is removed the first one is, and nothing goes on after that.
rv_area ¦ inv-clean-stuck ¦     let outcome = delete_volume(&mut area, &mut volumes.work.refs[..chunks], vol, &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.mounted ¦     if vol == 127 {⏎        let _ = delete_volume(&mut area, &mut volumes.work.refs[..chunks], 0, &mut volumes.work.buffer);⏎        loop {}⏎    }⏎    let outcome = delete_volume(&mut area, &mut volumes.work.refs[..chunks], vol, &mut volumes.work.buffer);⏎    volumes.medium = area.medium;⏎    volumes.mounted
# Recovery says that it is done while an operation is still pending.
rv_area ¦ inv-recover-said-done ¦     if matches!(outcome, Outcome::Done) && pending(volumes) != 0 {⏎        return Outcome::Refused; ¦     if matches!(outcome, Outcome::Done) && pending(volumes) != 0 {⏎        return Outcome::Done;
# Stricter: recovery leaves the pending operation in the draft, sees that at its end, and never says that it is done (the power cuts of D1 see it).
~rv_area ¦ inv-recover-unfinished ¦         volumes.work.draft[word] = 0;⏎        word += 1; ¦         word += 1;
# The upgrade does not see that every other machine has a volume.
rv_area ¦ inv-upgrade-attached ¦             return Outcome::Refused;⏎        }⏎        vm += 1;⏎    }⏎    convert( ¦             return Outcome::Refused;⏎        }⏎        vm += 2;⏎    }⏎    convert(
# The volumes can still be used by number after the upgrade.
rv_area ¦ inv-upgrade-usable ¦     volumes.usable = false;⏎    volumes.mounted = false;⏎    if matches!(outcome, Outcome::Done) {⏎        area_named(hw, id, true); ¦     if matches!(outcome, Outcome::Done) {⏎        area_named(hw, id, true);
# Stricter: the request is refused all the same, as `open` takes only an area of 0.1, but it closes the area as well.
~rv_area ¦ inv-serve-looks-again ¦     if disks.volumes.mounted {⏎        return false;⏎    }⏎ ¦ 
# Outside the proofs: `stor format anyway` goes over an area of 0.2 (no contract says what is not made new; src/cuts sees it).
~rv_area ¦ inv-renew-anyway ¦     if words[0] == HAS_INVENTORY {⏎        *kept = true;⏎        return true;⏎    }⏎ ¦ 
# Outside the proofs: an area of 0.2 on a USB disk that is plugged in again is not known by its ID (what a disk is known by is in no contract; a boot with a stick has to see it, G2).
~rv_usb ¦ inv-usb-stranger ¦ if kind == HAS_VOLUMES || kind == HAS_INVENTORY { ¦ if kind == HAS_VOLUMES {
# A target of a CLEAN can be made.
rv_area ¦ inv-make-under-clean ¦     let vol = target(volumes, i, BUILD);⏎    if vol >= VOLUMES { ¦     let vol = target(volumes, i, CLEAN);⏎    if vol >= VOLUMES {
# ---- a machine stands still, and its state (C1)

# A machine that stands still is still held by its processor, so its memory is nobody else's to copy.
rv_vm ¦ c1-park-keeps-hold ¦     hw_release(hw, slot);⏎    set_own(local, slot, OWN_PARKED, job); ¦     set_own(local, slot, OWN_PARKED, job);
# The cut is made while a drive still has something to do for the machine.
rv_vm ¦ c1-cut-undrained ¦     if !drained(slots, vm) || !parked(hw, vm, generation) { ¦     if !parked(hw, vm, generation) {
# A machine counts as standing still though one of its processors has not answered.
rv_vm ¦ c1-parked-not-clear ¦         if !clear_of(hw, cpu, vm) {⏎            return false;⏎        }⏎        cpu += 1; ¦         clear_of(hw, cpu, vm);⏎        cpu += 1;
# A machine that goes on has the host's counter, not its own.
rv_vm ¦ c1-tsc-offset-lost ¦ hw_vmwrite(hw, TSC_OFFSET, own(local, slot, OWN_CLOCK)) != 0 ¦ hw_vmwrite(hw, TSC_OFFSET, 0) != 0
# The timer of a machine that goes on is reckoned from the host's counter.
rv_vm ¦ c1-timer-by-host-clock ¦ let timer = left_until(deadline, now.wrapping_add(own(local, slot, OWN_CLOCK))); ¦ let timer = left_until(deadline, now);
# An interrupt that was on its way in when the machine was stopped is lost.
rv_vm ¦ c1-event-lost ¦         mark(local, slot, OWN_WAITING, vectoring % 256, true); ¦ 
# A processor's state is put in without a look at its vector registers.
rv_vm ¦ c1-vectors-unchecked ¦  || !slot_fits(hw, &words, on)⏎ ¦  || !slot_fits(hw, &words, 1)⏎
# XCR0 is not checked before it is put in. No evidence by itself: the proof names the check that is taken out. See c1-xcr0-against-itself.
rv_vm ¦ c1-xcr0-unchecked ¦  || !xcr0_fits(on, config.xcr0_may) || !slot_fits ¦  || !slot_fits
# A state that is put in does not count as new, so what the processor had before is used.
rv_vm ¦ c1-import-not-afresh ¦     hw_slot_in(hw, config, slot, on, &words);⏎    saved.afresh[slot as usize] = 1;⏎ ¦     hw_slot_in(hw, config, slot, on, &words);⏎
# The fields of the VMCS are put in the next processor's place.
rv_vm ¦ c1-field-of-next-place ¦     saved.fields[(slot * 51 + j) as usize] = value; ¦     saved.fields[((slot * 51 + j + 1) % 816) as usize] = value;
# A processor goes on with another order than the one it stopped with.
rv_vm ¦ c1-goes-on-with-another-order ¦     set_own(local, slot, OWN_ORDER, order);⏎    set_own(local, slot, OWN_PARKED, 0); ¦     set_own(local, slot, OWN_ORDER, order + 1);⏎    set_own(local, slot, OWN_PARKED, 0);
# Outside the proofs: an answer to the job before counts for this one (mailbox words are in no contract). test-regress.sh sees it.
~rv_vm ¦ c1-stale-answer ¦  && mail(hw, k, MAIL_DID) == generation⏎ ¦ ⏎
# Outside the proofs: a machine's counter does not go on from the cut (nor is its clock's word). test-regress.sh sees it.
~rv_vm ¦ c1-clock-not-set-back ¦ let clock = clock_from(hw_word_get(hw, owner_at(vm, OWNER_CUT)), hw_tsc(hw)); ¦ let clock = hw_word_get(hw, owner_at(vm, OWNER_CLOCK));
# A saved state is taken with registers beside the VMCS that do not fit.
rv_state ¦ c1-aux-unchecked ¦     if !aux_fits(r, p) || !apic_fits(r) || !vectors_fit(r, p) { ¦     if !apic_fits(r) || !vectors_fit(r, p) {
# A saved state is taken with vector registers that do not fit.
rv_state ¦ c1-state-vectors-unchecked ¦     if !aux_fits(r, p) || !apic_fits(r) || !vectors_fit(r, p) { ¦     if !aux_fits(r, p) || !apic_fits(r) {
# A saved state is taken with fields of the VMCS that do not fit.
rv_state ¦ c1-fields-unchecked ¦  && fields_fit(r, p) && segments_fit(r) &&  ¦  && segments_fit(r) && 
# A saved counter is taken though its rate was found in another way.
rv_state ¦ c1-rate-source-ignored ¦     if source != now_source || khz == 0 ¦     if khz == 0
# The counter's rate may be ten times as far off.
rv_state ¦ c1-rate-bound-wide ¦ apart * 1000000 <= khz * RATE_BOUND ¦ apart * 100000 <= khz * RATE_BOUND
# The last word of a record is written from the wrong place. The proof's search stops at its limit, which is weak; test-state.py refuses it too.
rv_state ¦ c1-write-offset ¦ else { values[i - 411] }; ¦ else { values[if i == 1023 { 101 } else { i - 410 }] };
# A record's words are read from one place too early.
rv_state ¦ c1-read-offset ¦ else { r[n + 411] }; ¦ else { r[n + 410] };
# Vector registers are written down with the parts that are not in use as they are.
rv_state ¦ c1-vectors-not-normal ¦ else { value & vector_mask(p, on, i as u64) }; ¦ else { value };
# XCR0 is compared with itself, not with what the machine may have.
rv_vm ¦ c1-xcr0-against-itself ¦  || !xcr0_fits(on, config.xcr0_may) || !slot_fits ¦  || !xcr0_fits(on, on) || !slot_fits

# ---- the disk is booted only once the network card stops (G1)

# Outside the proofs: the disk is booted though the network card may still write to memory (what a device does is in no contract). test-regress.sh sees it.
~rv_shell ¦ x-boot-card-unasked ¦             put_text(hw, b"the network card does not stop: system reboot instead\r\n");⏎            return NEXT_KEY; ¦             shell.open = false;⏎            return BOOT;

# ---- switches, the router and the uplink (N2)

# A port is changed while its machine runs.
rv_switch ¦ n2-port-while-it-runs ¦     let stopped = !in_set(busy, vm);⏎    if !stopped { ¦     let stopped = true;⏎    if !stopped {
# A clone's port is made while a machine runs there.
rv_switch ¦ n2-inherit-while-it-runs ¦     if in_set(busy, to) { ¦     if in_set(busy, from) {
# The policy generation does not grow with a gateway.
rv_switch ¦ n2-gateway-same-policy ¦     new.policy = policy + 1;⏎ ¦     new.policy = policy;⏎
# The same, of the generation that the uplink's row keeps.
rv_switch ¦ n2-gateway-policy-not-kept ¦     graph.uplink.binding = policy + 1;⏎ ¦     graph.uplink.binding = policy;⏎
# A gateway stays that the graph is not fine with.
rv_switch ¦ n2-gateway-stays ¦         graph.gateways[i as usize] = was;⏎ ¦
# A second gateway in a segment.
rv_switch ¦ n2-second-gateway ¦     if managed(graph, switch, vlan) {⏎        return GATEWAY_EXISTS; ¦     if managed(graph, switch, 0) {⏎        return GATEWAY_EXISTS;
# A gateway whose network is the one outside.
rv_switch ¦ n2-gateway-overlaps-outside ¦     if taken(graph, address) || meets(address, outside, mask) { ¦     if taken(graph, address) {
# Networks meet only if their addresses are the same.
rv_switch ¦ n2-meets-by-address ¦     let both = mask & 0xffff_ff00; ¦     let both = 0xffff_ffff;
# A gateway for a segment whose machines run.
rv_switch ¦ n2-gateway-while-they-run ¦     if any_joined(graph, busy, switch, vlan) {⏎        return STOP_FIRST;⏎    }⏎    let mut i: u64 = 0;⏎    while i < 16 {⏎        if graph.gateways[i as usize].switch == 0 { ¦     let mut i: u64 = 0;⏎    while i < 16 {⏎        if graph.gateways[i as usize].switch == 0 {
# A gateway goes to which something is forwarded.
rv_switch ¦ n2-ungateway-beside-forwards ¦     if any_joined(graph, forwarded, switch, vlan) { ¦     if any_joined(graph, 0, switch, vlan) {
# The machines of a VID are taken without the switch.
rv_switch ¦ n2-ungateway-another-one ¦         if g.switch == switch && g.vlan == vlan {⏎            return if regate(graph, i, &NO_GATEWAY) ¦         if g.vlan == vlan {⏎            return if regate(graph, i, &NO_GATEWAY)
# An uplink beside forwards.
rv_switch ¦ n2-uplink-beside-forwards ¦     if forwarded != 0 || leads_out(graph) { ¦     if leads_out(graph) {
# An uplink is made while machines run.
rv_switch ¦ n2-uplink-while-they-run ¦     if busy != 0 {⏎        return STOP_ALL_FIRST;⏎    }⏎    if station == 0 { ¦     if station == 0 {
# An uplink of no card.
rv_switch ¦ n2-uplink-of-no-card ¦     if station == 0 {⏎        return NEEDS_DIRECT;⏎    }⏎ ¦
# A second uplink takes the place of the first.
rv_switch ¦ n2-second-uplink ¦     if graph.uplink.mode != PRIVATE {⏎        return UPLINK_IN_USE;⏎    }⏎    if mode != ACCESS && ¦     if mode != ACCESS &&
# The uplink's policy generation does not grow.
rv_switch ¦ n2-uplink-same-policy ¦     new.binding = was.binding + 1;⏎    graph.uplink = new; ¦     new.binding = was.binding;⏎    graph.uplink = new;
# An uplink goes while machines run.
rv_switch ¦ n2-unuplink-while-they-run ¦     if busy != 0 {⏎        return STOP_ALL_FIRST;⏎    }⏎    if relink(graph, &NO_PORT) ¦     if relink(graph, &NO_PORT)
# Two uplinks are the same, whichever card they are of.
rv_switch ¦ n2-same-port-any-card ¦ a.count == b.count && a.mac == b.mac && ¦ a.count == b.count &&
# Two uplinks are the same, whichever last VLAN they have.
rv_switch ¦ n2-same-port-any-vlan ¦  && a.vlans[7] == b.vlans[7] ¦
# A forward is made beside an uplink.
rv_switch ¦ n2-forward-beside-uplink ¦     if graph.uplink.mode != PRIVATE {⏎        return UPLINK_IN_USE;⏎    }⏎    let mode = ¦     let mode =
# A forward is made to a trunk.
rv_switch ¦ n2-forward-to-a-trunk ¦     if mode == PRIVATE || mode == ACCESS && home(graph, vm).mode >= 2 { DONE } ¦     if mode == PRIVATE || mode != ACCESS || home(graph, vm).mode >= 2 { DONE }
# Outside the proofs: a forward to a segment that has no way out is refused by the compiled test and by net-switch.py's `forwards`.
~rv_switch ¦ n2-forward-to-a-routed-one ¦ mode == ACCESS && home(graph, vm).mode >= 2 { DONE } ¦ mode == ACCESS && home(graph, vm).mode >= 1 { DONE }
# The machine's own gateway is another switch's, with the same VID.
rv_switch ¦ n2-home-by-vlan ¦         if g.switch != 0 && g.switch == p.switch && g.vlan == p.vlans[0] {⏎            return Gateway ¦         if g.switch != 0 && g.vlan == p.vlans[0] {⏎            return Gateway
# On the drive a card's address has its first byte lowest: a port is written as it is in the graph.
rv_switch ¦ n2-port-row-unturned ¦         turned(p.mac), private, p.binding, ¦         turned(p.mac / 2), private, p.binding,
# The same for the uplink.
rv_switch ¦ n2-uplink-row-unturned ¦         turned(p.mac), p.profile, p.binding, ¦         turned(p.mac / 2), p.profile, p.binding,
# The uplink's role is written as the graph's mode.
rv_switch ¦ n2-uplink-row-mode ¦     let role = if p.mode < 2 { 0 } else { p.mode - 1 }; ¦     let role = if p.mode < 2 { 0 } else { p.mode };
# A port's row loses its last word, the binding.
rv_switch ¦ n2-port-row-short ¦     while i < 14 {⏎        row[(12 + i) as usize] ¦     while i < 13 {⏎        row[(12 + i) as usize]
# A forward's row has no binding.
rv_switch ¦ n2-forward-row-unbound ¦     [port, id, binding, inner, 0, 0, 0, 0] ¦     [port, id, 0, inner, 0, 0, 0, 0]
# The guest is told its card's address the wrong way round.
rv_switch ¦ n2-plan-another-card ¦         mac: turned(p.mac),⏎        port: ¦         mac: p.mac,⏎        port:
# The guest is told that a port is up that is not plugged in.
rv_switch ¦ n2-plan-link-up ¦         link: if p.mode == UNPLUGGED { 2 } else { 1 }, ¦         link: 1,
# Lists of VLANs are taken as they are typed, twice the same or more than 4094.
rv_switch ¦ n2-list-unchecked ¦     if !vlans_fine(&p) {⏎        return none;⏎    }⏎    Vlans ¦     Vlans
# A number that is too large.
rv_switch ¦ n2-number-too-large ¦         if value > most {⏎ ¦         if value > most * 10 {⏎
# A digit counts for one more than it is.
rv_switch ¦ n2-number-no-digit ¦         value = value * 10 + (c - 48) as u64; ¦         value = value * 10 + (c - 47) as u64;
# ---- After the review of the second wave.
# What a packet carries is not looked at before it is led on: its checksums, how long TCP's header is, UDP's length.
rv_switch ¦ n2r-body-unseen ¦ == LED_ON) && !body_fine(f) { ¦ == LED_ON) && f.len > 1518 {
# TCP's checksum is not looked at.
rv_switch ¦ n2r-tcp-any-sum ¦  && (about + total - 20 + body_sum(f, total - 20)) % 65535 == 0; ¦ ;
# TCP's header may be shorter than the shortest.
rv_switch ¦ n2r-tcp-short-header ¦ total >= 40 && header >= 20 && ¦ total >= 40 &&
# UDP may say that it is longer than its packet.
rv_switch ¦ n2r-udp-too-long ¦ len >= 8 && len + 20 <= total && ¦ len >= 8 && len <= 1480 &&
# A card's address of more than six bytes is cut to six, so that it looks like one.
rv_switch ¦ n2r-card-cut ¦     if word < 0x1_0000_0000_0000 { turned(word) } else { word } ¦     turned(word)
# The cable of a machine that is saved is taken out.
rv_switch ¦ n2r-unplug-sealed ¦     if in_set(sealed, vm) { ¦     if in_set(0, vm) {
# An uplink for another card is taken for the same.
rv_switch ¦ n2r-any-profile ¦  && a.profile == b.profile ¦ 
# A place that is held is opened.
rv_net ¦ n2r-held-opens ¦     if held(wires, vm) {⏎        return;⏎    }⏎    let owner ¦     let owner
# A place is shut, but nothing says that it is held.
rv_net ¦ n2r-hold-forgotten ¦     wires.held = wires.held | 1 << vm % 64; ¦     wires.held = wires.held | 0 << vm % 64;
# What comes in by a way is noted as by another machine's.
rv_net ¦ n2r-way-back-gone ¦             if !leads_to(ways, port, vm, inner) {⏎                return NO_WAY;⏎            }⏎            hw_word_put(hw, CONNECTIONS ¦             hw_word_put(hw, CONNECTIONS
# Two ways lead to a machine's port, no peer is noted, and what it sends leaves by the first (tools/net-switch.py: two_ways, many_ways).
rv_net ¦ n2r-first-way ¦     if forks(ways, vm, inner) { 0 } else { way_out(ways, vm, inner) }⏎}⏎⏎/// The connection for what a machine sends: ¦     way_out(ways, vm, inner)⏎}⏎⏎/// The connection for what a machine sends:
# A peer's port that came in by one way comes in by another at once (two_ways, waiting_tcp).
rv_net ¦ n2r-two-alike ¦             if t.there != there && kept_for(t.what, used, times.now) { ¦             if t.there + 1 == there && kept_for(t.what, used, times.now) {
# Outside the proofs: the card's registers, and what is on the drive of it (uplink_doubts).
~rv_net ¦ n2r-another-card ¦  || want.profile != profile_now(hw) { ¦  {
# Outside the proofs: ratvisor's own word for the card is believed while the way is open (uplink_doubts).
~rv_net ¦ n2r-tend-by-word ¦ .mode && nic_healthy(hw) && card_for( ¦ .mode && card_for(
# Outside the proofs: and before it is opened (uplink_doubts).
~rv_net ¦ n2r-open-by-word ¦ || !nic_healthy(hw) || card_for( ¦ || card_for(
# Outside the proofs: a card that sends nothing runs (uplink_doubts).
~rv_nic ¦ n2r-sends-nothing ¦  && bit(hw_nic_get(hw, TCTL), 1) ¦ 
# Outside the proofs: who waits for the card, and when the gates are looked at again (full, pressed, leases).
~rv_net ¦ n2r-full-serves-none ¦     while i < 8 {⏎        let frame = from_inside( ¦     while i < 0 {⏎        let frame = from_inside(
# Outside the proofs: while the card has no room, those that sent outside wait without an end (full).
~rv_net ¦ n2r-full-for-ever ¦ false, since < PATIENCE); ¦ false, since < 0x1_0000_0000);
# Outside the proofs: all with a way outside wait for the firmware's card (pressed).
~rv_net ¦ n2r-pressed-all-wait ¦  && wires.outward >> vm & 1 != 0) { ¦ ) {
# Outside the proofs: and for as long as frames come (pressed).
~rv_net ¦ n2r-pressed-for-ever ¦ (wires.sent || received != 0 && wires.waits < 8); ¦ (wires.sent || received != 0);
# Outside the proofs: the batch goes on with the gates of the address before (leases).
~rv_net ¦ n2r-lease-goes-on ¦         if address(lease) != ip || lease.mask != mask {⏎            return nothing(true);⏎        }⏎        if len == 0 ¦         if address(lease) > 0xffff_ffff || lease.mask != lease.mask {⏎            return nothing(true);⏎        }⏎        if len == 0
# Outside the proofs: another mask ends no connection (leases).
~rv_net ¦ n2r-moved-mask ¦     if now == wires.outside && (now == 0 || lease.mask == wires.mask) { ¦     if now == wires.outside {
# Outside the proofs: gates. A start that was not finished doesn't hold the place, so the next turn opens its gate.
~rv_shell ¦ n2r-stuck-not-held ¦         keep_shut(wires, number);⏎ ¦ 
# The words of a place are written anew while a processor may be in it: the proof has it that nothing is written after such a start.
rv_shell ¦ n2r-stuck-place-anew ¦ another does not let go: stop it, and start it again\r\n");⏎        return FAILED; ¦ another does not let go: stop it, and start it again\r\n");⏎        put_place(hw, &wires.graph, vms, disks, number, vms.owner[slot]);⏎        return FAILED;
# Outside the proofs: which command is refused. A way to a suspended machine is made or taken away.
~rv_shell ¦ n2r-unforward-sealed ¦     if sealed(disks, whose) { ¦     if false {
# In place of `gate-leave-ways`: a way in is open to a machine that is stopped.
rv_net ¦ n2-way-to-a-stopped-one ¦     stage_of(hw, wires, vm) == OPEN && wires.bound[ ¦     wires.bound[
# A way in is open although the machine's port is another by now.
rv_net ¦ n2-way-to-another-binding ¦     stage_of(hw, wires, vm) == OPEN && wires.bound[vm as usize] == wires.graph.ports[vm as usize].binding ¦     stage_of(hw, wires, vm) == OPEN
# In place of `gate-leave-talks`: the next machine in a place has the connections of the one before.
rv_net ¦ n2-leave-keeps-talks ¦     wires.gates[(vm % 64) as usize].stage = SHUT;⏎    disconnect(hw, fours, sixes, vm);⏎ ¦     wires.gates[(vm % 64) as usize].stage = SHUT;⏎
# A machine is let in with the connections of the one before.
rv_net ¦ n2-admit-keeps-talks ¦     leave(hw, wires, lease, fours, sixes, vm);⏎    if held(wires, vm) { ¦     if held(wires, vm) {
# Outside the proofs: which owner the gate is opened for is a shared word, of which the proofs know nothing; the compiled test and net-switch.py have it.
~rv_net ¦ n2-admit-any-owner ¦     wires.gates[(vm % 64) as usize] = Gate { stage: if fresh { FRESH } else { OPEN }, owner, binding }; ¦     wires.gates[(vm % 64) as usize] = Gate { stage: if fresh { FRESH } else { OPEN }, owner: owner / 2, binding };
# Outside the proofs: a machine is let in for another binding. `clone` and `edits` see it.
~rv_net ¦ n2-admit-binding-before ¦     let binding = wires.graph.ports[(vm % 64) as usize].binding;⏎    wires.gates ¦     let binding = wires.graph.ports[(vm % 64) as usize].binding / 2;⏎    wires.gates
# All ways in stay, open or not.
rv_net ¦ n2-ways-stay-open ¦         if found != 0 && !is_open(hw, wires, found) { ¦         if found == 0 && !is_open(hw, wires, found) {
# Outside the proofs: a second way in from a port takes the first one's place. `forwards` sees it.
~rv_net ¦ n2-port-taken-twice ¦     if way_in(ways, port) != 0 {⏎        return PORT_TAKEN;⏎    }⏎    if port == 0 ¦     if port == 0
# Ways in are made for a port that the machine had before.
rv_net ¦ n2-forward-keeps-binding ¦         wires.bound[(vm % 64) as usize] = binding;⏎ ¦
# A forward comes back for a binding that is no more.
rv_net ¦ n2-forward-back-any ¦     if vm >= 64 || wires.graph.ports[(vm % 64) as usize].binding != binding || wires.bound ¦     if vm >= 64 || wires.bound
# One from a port that has a way in already.
rv_net ¦ back-port-twice ¦     if way_in(ways, port) != 0 {⏎        return PORT_TAKEN;⏎    }⏎    ways.ways[slot] ¦     ways.ways[slot]
# It leads to the port outside, not to the one that the inventory has.
rv_net ¦ back-inner-port ¦     ways.ways[slot] = port + inner * 0x1_0000 ¦     ways.ways[slot] = port + port * 0x1_0000
# The ways in of before stay beside those of the inventory.
rv_net ¦ back-old-ways-stay ¦     ways.ways = [0; 64];⏎    let mut vm: usize = 0; ¦     let mut vm: usize = 0;
# The inventory's last forward is left out.
rv_shell ¦ back-last-row ¦     while i < 64 {⏎        let at = 5696 + i * 8;⏎        if bank[at] != 0 {⏎            let vm ¦     while i < 63 {⏎        let at = 5696 + i * 8;⏎        if bank[at] != 0 {⏎            let vm
# A forward of no machine leads to the first one.
rv_shell ¦ back-nobody ¦ let vm = if bank[at + 1] == 0 { 64 } else { place_of(bank, bank[at + 1]) };⏎            if forward_back ¦ let vm = if bank[at + 1] == 0 { 0 } else { place_of(bank, bank[at + 1]) };⏎            if forward_back
# One cannot be, and those before it stay.
rv_shell ¦ back-half-stays ¦                 ways.ways = [0; 64];⏎                return false; ¦                 return false;
# The ways in are not made, and nobody is told.
rv_shell ¦ follow-ways-unled ¦     if !lead_back(&disks.volumes.work.graph, &mut shell.wires, &mut shell.ways) { ¦     if false {
# A forward to a machine that has no way out, or beside an uplink.
rv_net ¦ n2-forward-unasked ¦     if why != DONE {⏎        return why;⏎    }⏎    if way_in ¦     if way_in
# The way over the uplink opens that was looked at for another uplink.
rv_net ¦ n2-open-another-uplink ¦     if wires.way.stage != WAY_READY || !same_port(&wires.way.wanted, &wires.graph.uplink) { ¦     if wires.way.stage != WAY_READY {
# It opens again after a doubt, without a look at the card.
rv_net ¦ n2-open-from-doubt ¦     if wires.way.stage != WAY_READY || !same_port ¦     if wires.way.stage != WAY_READY && wires.way.stage != WAY_DOUBT || !same_port
# After a doubt it is only shut, so that NAT has the card.
rv_net ¦ n2-doubt-is-nat ¦     wires.way = Way { stage: WAY_DOUBT, generation: 0, wanted: NO_PORT };⏎    hang_up ¦     wires.way = Way { stage: WAY_SHUT, generation: 0, wanted: NO_PORT };⏎    hang_up
# The card is given back while the graph has an uplink.
rv_net ¦ n2-close-with-uplink ¦     if wires.graph.uplink.mode != PRIVATE {⏎        return REFUSED;⏎    }⏎    hang_up ¦     hang_up
# Connections stay when the card changes its role.
rv_net ¦ n2-hang-up-not-all ¦     while n < COUNT {⏎        fours[n as usize] = NO_TALK;⏎        hw_word_put(hw, CONNECTIONS + n, 0); ¦     while n < COUNT - 1 {⏎        fours[n as usize] = NO_TALK;⏎        hw_word_put(hw, CONNECTIONS + n, 0);
# Outside the proofs: which card is there is the hardware's answer. Any profile that ratvisor drives is given a bridge; the compiled test sees it.
~rv_net ¦ n2-any-profile ¦     if profile_now(hw) != BRIDGES || hw_net_mac(hw) == 0 { ¦     if profile_now(hw) == 0 || hw_net_mac(hw) == 0 {
# Outside the proofs: the same for a card with another address than the saved one.
~rv_net ¦ n2-any-station ¦     if want.mac != station_now(hw) || want ¦     if want.mac == 0 || want
# Outside the proofs: the way opens though the card was started again since it was looked at. No compiled scenario sees it any more, as a card
# that only stopped is refused by its registers too.
~rv_net ¦ n2-open-after-a-reset ¦     if wires.way.generation != nic_generation(hw) || !nic_healthy(hw) || card_for ¦     if !nic_healthy(hw) || card_for
# The link's interrupt goes to the next machine.
rv_vm ¦ n2-link-told-to-another ¦     deliver(hw, vm, to, data);⏎    let_go(hw, vm);⏎    true ¦     deliver(hw, vm + 1, to, data);⏎    let_go(hw, vm);⏎    true
# Outside the proofs: what virtio shows is in no contract. A machine has a card only if ratvisor has one; the compiled test sees it.
~rv_vm ¦ n2-card-of-the-real-one ¦ if dev == NET { true } else { sectors_in ¦ if dev == NET { hw_net_mac(hw) != 0 } else { sectors_in
# Outside the proofs: the card has the address of the machine's place, not the assigned one.
~rv_vm ¦ n2-card-of-the-place ¦     if own != 0 { own % 0x1_0000_0000_0000 } else { card_mac(vm) } ¦     if own == 0 { own % 0x1_0000_0000_0000 } else { card_mac(vm) }
# Outside the proofs: the link is up at a port that is not plugged in.
~rv_vm ¦ n2-link-always-up ¦ else if at == 6 && !link_down(hw, vm) { 1 } ¦ else if at == 6 { 1 }
# Outside the proofs: the guest is not told that its link changed.
~rv_vm ¦ n2-link-not-told ¦     deliver(hw, vm, to, data);⏎    let_go(hw, vm);⏎    true ¦     let_go(hw, vm);⏎    true
# A trunk's first VLAN is as good as an access port's.
rv_switch ¦ n2-home-of-a-trunk ¦     if p.mode != ACCESS {⏎        return NO_GATEWAY; ¦     if p.mode < ACCESS {⏎        return NO_GATEWAY;
# A machine sends with any address in its segment.
rv_switch ¦ n2-path-any-sender ¦     if from != g.address {⏎        return denied;⏎    }⏎ ¦
# A segment that only routes has a way outside.
rv_switch ¦ n2-path-route-is-nat ¦     let nat = g.mode >= 2 && graph.uplink.mode == PRIVATE; ¦     let nat = g.mode >= 1 && graph.uplink.mode == PRIVATE;
# NAT goes on beside an uplink.
rv_switch ¦ n2-path-nat-beside-uplink ¦     let nat = g.mode >= 2 && graph.uplink.mode == PRIVATE; ¦     let nat = g.mode >= 2;
# What is for a local network goes outside if no machine there gets it.
rv_switch ¦ n2-path-local-outside ¦     if !local_net(graph, to) { ¦     if !local_net(graph, to) || to % 256 >= 66 {
# The last hop is led on.
rv_switch ¦ n2-path-last-hop ¦     if one(f, 22) < 2 { ¦     if one(f, 22) < 1 {
# A packet from a segment that does not route is led on.
rv_switch ¦ n2-path-from-any-mode ¦     if g.mode % 2 != 1 || there < 2 ¦     if there < 2
# And one into such a segment.
rv_switch ¦ n2-path-into-any-mode ¦ h.vlan != g.vlan && h.mode % 2 == 1 && h.address == to ¦ h.vlan != g.vlan && h.address == to
# And one to a segment at another switch.
rv_switch ¦ n2-path-other-switch ¦     if h.switch == g.switch && h.vlan ¦     if h.switch != 0 && h.vlan
# And one for an address that the machine in that place has not.
rv_switch ¦ n2-path-by-number ¦ h.mode % 2 == 1 && h.address == to { ¦ h.mode % 2 == 1 {
# A wrong checksum is led on, and made right.
rv_switch ¦ n2-path-checksum ¦ || head_sum(f) % 65535 != 0 { ¦ {
# A packet that says it is longer than its frame.
rv_switch ¦ n2-path-long ¦ total < 28 || total + 14 > f.len || ¦ total < 28 ||
# The router leads on with the sender's card.
rv_switch ¦ n2-led-by-another-card ¦ 0x02, 0x72, 0x61, 0x74, 0x76, 0x01,⏎ ¦ 0x02, 0x72, 0x61, 0x74, 0x76, 0x02,⏎
# With every hop left.
rv_switch ¦ n2-led-hops-stay ¦     new.bytes[22] = new.bytes[22] - 1;⏎ ¦
# With the checksum of before.
rv_switch ¦ n2-led-checksum-stays ¦     let sum = head_sum(f) - two(f, 24) - 256; ¦     let sum = head_sum(f) - two(f, 24);
# Outside the proofs: pieces and options are led on. `unrouted` of tools/net-switch.py sees both.
~rv_switch ¦ n2-path-pieces ¦ || two(f, 20) % 0x4000 != 0 || ¦ ||
# Outside the proofs: the same for what another machine's card asks of DHCP. `given` sees it.
~rv_switch ¦ n2-path-dhcp-any-card ¦ f.len >= 282 && card(f, 70) == graph.ports[vm as usize].mac { ¦ f.len >= 282 {
# A frame that is led on is given to the machine that sent it.
rv_net ¦ n2-serve-back ¦         if net_give_wide(hw, layout, turns, to, FROM_INSIDE, len) >= 64 { ¦         if net_give_wide(hw, layout, turns, vm, FROM_INSIDE, len) >= 64 {
# It is given as it came.
rv_net ¦ n2-serve-unchanged ¦         render(hw, &new, false, false, 0, len); ¦         render(hw, f, false, false, 0, len);
# What the router denies goes outside.
rv_net ¦ n2-serve-denied-too ¦     let p = path(&wires.graph, vm, f);⏎    if p.what == LED_OUT ¦     let mut p = path(&wires.graph, vm, f);⏎    if p.what == 4 {⏎        p.what = LED_OUT;⏎    }⏎    if p.what == LED_OUT
# A stopped machine, or a new one, gets what is led on.
rv_net ¦ n2-serve-to-any-stage ¦     if p.what == LED_ON && stage_of(hw, wires, p.to) == OPEN { ¦     if p.what == LED_ON {
# Whoever is at a switch is in no segment, so what comes back is for its private address.
rv_net ¦ n2-gates-private-has-a-home ¦         if wires.graph.ports[vm as usize].mode != PRIVATE {⏎            let g = home(&wires.graph, vm); ¦         all.homes[vm as usize] = 0x0a28_0a02;⏎        if wires.graph.ports[vm as usize].mode != PRIVATE {⏎            let g = home(&wires.graph, vm);
# Outside the proofs: whoever is outside may say that it is in a segment, and a forward brings it in. `natted` sees it.
~rv_net ¦ n2-gates-no-nets ¦             all.nets[n as usize] = wires.graph.gateways[n as usize].address; ¦             all.nets[n as usize] = 0;
# Outside the proofs: connections of an address that ratvisor has no more. `natted` sees it.
~rv_net ¦ n2-moved-keeps-talks ¦     if wires.outside != 0 {⏎ ¦     if false {⏎
# Outside the proofs: nobody is told of its cable. `cables` sees it.
~rv_net ¦ n2-links-untold ¦         let cut = link_down(hw, vm); ¦         let cut = wires.cut >> vm & 1 != 0;
# A frame from a machine goes to the card, whatever the verdict says of the uplink.
rv_net ¦ n2-wire-gets-local ¦                 if v.uplink {⏎                    to_wire( ¦                 if v.why == 0 {⏎                    to_wire(
# It goes there also when the way is not open.
rv_net ¦ n2-wire-while-shut ¦     if goes_through(wires) {⏎        let had ¦     if wires.way.stage < 5 {⏎        let had
# It has a tag at an access port, or none at a trunk.
rv_net ¦ n2-wire-tag-turned ¦         render(hw, f, had, v.uplink_tagged, v.vlan, len); ¦         render(hw, f, had, !v.uplink_tagged, v.vlan, len);
# The tag has another VLAN.
rv_net ¦ n2-wire-other-vlan ¦         render(hw, f, had, v.uplink_tagged, v.vlan, len); ¦         render(hw, f, had, v.uplink_tagged, 1, len);
# What comes over the wire is told apart as if machine 0 had sent it.
rv_net ¦ n2-wire-is-machine-0 ¦     let v = verdict(&wires.graph, UPLINK, &f); ¦     let v = verdict(&wires.graph, 0, &f);
# What breaks a rule is only counted.
rv_net ¦ n2-wire-refused-goes-on ¦             wires.wire_refused += 1;⏎        }⏎        return true; ¦             wires.wire_refused += 1;⏎        }
# Frames go in and out over the uplink while the way is not open yet.
rv_net ¦ n2-wire-in-while-shut ¦     wires.way.stage == WAY_OPEN && same_port(&wires.way.wanted, &wires.graph.uplink)⏎} ¦     wires.way.stage != WAY_SHUT && same_port(&wires.way.wanted, &wires.graph.uplink)⏎}
# What comes over the wire is taken in for the graph's uplink whatever stage its way is at, also while it is shut.
rv_net ¦ w5-wire-opens-itself ¦     if !goes_through(wires) {⏎        return false;⏎    }⏎    let len = nic_take_wide( ¦     let was = wires.way.stage;⏎    wires.way.stage = WAY_OPEN;⏎    if !goes_through(wires) {⏎        wires.way.stage = was;⏎        return false;⏎    }⏎    wires.way.stage = was;⏎    let len = nic_take_wide(
# The way counts as open for another uplink than the graph's.
rv_net ¦ n2-through-any-uplink ¦     wires.way.stage == WAY_OPEN && same_port(&wires.way.wanted, &wires.graph.uplink) ¦     wires.way.stage == WAY_OPEN
# A way in doubt opens as soon as there is a link.
rv_net ¦ n2-tend-opens-doubt ¦     if stage != WAY_WAITS && stage != WAY_OPEN { ¦     if stage != WAY_WAITS && stage != WAY_OPEN && stage != WAY_DOUBT {
# Whether what comes in over the wire has a tag is asked of machine 0's port.
rv_net ¦ n2-tags-of-0 ¦ TRUNK } else { graph.uplink.mode == TRUNK } ¦ TRUNK } else { graph.ports[0].mode == TRUNK }
# Outside the proofs: the way stays open though the link is lost. `uplink_doubts` sees it.
~rv_net ¦ n2-tend-link-lost ¦     if !same || !runs || stage == WAY_OPEN && !link { ¦     if !same || !runs {
# Outside the proofs: the way opens though there is no link. `uplink_doubts` sees it.
~rv_net ¦ n2-tend-without-link ¦     if link {⏎        wires.way.stage = WAY_OPEN;⏎    } ¦     wires.way.stage = WAY_OPEN;
# Outside the proofs: the way stays open though the card is another one, or has another address. `uplink_doubts` sees it.
~rv_net ¦ n2-tend-any-card ¦  && card_for(hw, &wires.way.wanted) == DONE;⏎    let link ¦ ;⏎    let link
# Nobody looks at the card.
rv_net ¦ n2-untended ¦     if stage != WAY_WAITS && stage != WAY_OPEN { ¦     if stage < 5 {
# Outside the proofs: what the card does not take is not counted. `uplink_doubts` sees it.
~rv_net ¦ n2-wire-full-uncounted ¦     lose(wires, 1);⏎}⏎⏎/// Takes ¦ }⏎⏎/// Takes
# Outside the proofs: nothing that comes over the wire is given to anybody. `uplink_access` sees it.
~rv_net ¦ n2-wire-deaf ¦     if !goes_through(wires) { ¦     if !goes_through(wires) || wires.way.stage < 5 {

# ---- a new processor's clock and its APIC's entries (C1, B1)

# A new place's clock is set first, and the loop that masks the entries goes over it.
rv_vm ¦ c1-cold-seven-entries ¦     while word < 6 {⏎        set_own(local, slot, OWN_TIMER + word, 0x1_0000);⏎        word += 1;⏎    }⏎    set_own(local, slot, OWN_CLOCK, COLD_CLOCK);⏎ ¦     set_own(local, slot, OWN_CLOCK, COLD_CLOCK);⏎    while word < 7 {⏎        set_own(local, slot, OWN_TIMER + word, 0x1_0000);⏎        word += 1;⏎    }⏎
# The last of the six entries of a new place's APIC is not masked.
rv_vm ¦ c1-cold-five-entries ¦     while word < 6 {⏎        set_own(local, slot, OWN_TIMER + word, 0x1_0000); ¦     while word < 5 {⏎        set_own(local, slot, OWN_TIMER + word, 0x1_0000);
# A new processor's clock is not the one that the cut is made by.
rv_vm ¦ c1-cold-clock-ahead ¦ const COLD_CLOCK: u64 = 0; ¦ const COLD_CLOCK: u64 = 0x1_0000;
# A write to an entry of the APIC goes to the word after it, and the last one to the clock.
rv_vm ¦ c1-entry-moves-clock ¦         set_own(local, slot, OWN_ENTRIES + (index - 0x833), value % 0x8_0000); ¦         set_own(local, slot, OWN_ENTRIES + 1 + (index - 0x833), value % 0x8_0000);
# The cut is noted by the host's counter, not by the machine's clock.
rv_vm ¦ c1-cut-by-raw-clock ¦     now.wrapping_add(ahead)⏎ ¦     now⏎
# A machine that goes on has the cut's time as its clock, not how far it is from now.
rv_vm ¦ c1-release-by-raw-clock ¦     cut.wrapping_sub(now)⏎ ¦     cut⏎

# ---- G2: the shell's gates, places and publication

# Outside the proofs: the shared words have no contracts. The compiled test sees each of the following (evidence/G2/controls.md).
# A place's words name everything but the owner's number, so its gate and its words still say the one before.
~rv_shell ¦ place-number-not-written ¦         hw_word_put(hw, owner_at(vm, OWNER_NAME + 1), vms.name_hi[slot]);⏎    }⏎    hw_word_put(hw, owner_at(vm, OWNER_GENERATION), generation); ¦         hw_word_put(hw, owner_at(vm, OWNER_NAME + 1), vms.name_hi[slot]);⏎    }
# Outside the proofs: the shared words. A machine starts in a place whose words are still those of the owner before.
~rv_shell ¦ start-place-not-written ¦     put_place(hw, &wires.graph, vms, disks, number, next_owner(vms.owner[slot]));⏎    identity_ask ¦     identity_ask
# Outside the proofs: that a place is worn out is only one of the reasons that the contract allows for a start that fails. A machine starts
# with the last number, and no owner after it has another one.
~rv_shell ¦ start-worn-out ¦     if is_worn(vms, slot) {⏎        // It is to stop ¦     if false {⏎        // It is to stop
# Outside the proofs: connections and gates of the turn after a command. The gate of an owner who is gone stays open and its connections stay.
~rv_shell ¦ place-old-owner-stays ¦                 gate_leave(hw, &mut shell.wires, &mut shell.lease, fours, sixes, vm); ¦
# Outside the proofs: gates. One opens while nobody knows which port the drive has for the machine.
~rv_shell ¦ place-opens-in-doubt ¦ !place_held(&shell.wires, vm) && !unavailable(disks) && ¦ !place_held(&shell.wires, vm) &&
# Outside the proofs: gates. `net unplug` waits for the drive before it shuts the gate.
~rv_shell ¦ unplug-gate-stays ¦         shell.wires.gates[(vm % 64) as usize].stage = SHUT;⏎        shell.placed[(vm % 64) as usize] = 0; ¦         shell.placed[(vm % 64) as usize] = shell.placed[(vm % 64) as usize];
# Outside the proofs: connections. It shuts the gate and keeps the machine's connections.
~rv_shell ¦ unplug-connections-stay ¦         shell.placed[(vm % 64) as usize] = 0; ¦
# Outside the proofs: which graph is used when the drive did not keep the change. The machines have it before the drive has.
~rv_shell ¦ graph-before-the-drive ¦     shell.told = save(hw, &mut shell.trial, disks);⏎    if shell.told != DONE {⏎        return; ¦     shell.told = save(hw, &mut shell.trial, disks);⏎    graph_put(&mut shell.wires.graph, &shell.trial);⏎    if shell.told != DONE {⏎        return;
# Outside the proofs: the card's answers. `net uplink` is kept without a look at the card.
~rv_shell ¦ uplink-card-unasked ¦     if cmd == CMD_NET_UPLINK && !card_fits(hw, shell, fours, sixes) { ¦     if false {
# The card gets a bridge's role while the connections outside go on.
rv_net ¦ uplink-connections-stay ¦     hang_up(hw, lease, fours, sixes);⏎    // From the start, whatever it did before ¦     // From the start, whatever it did before
# What the router decided about and what goes outside begin one byte apart.
rv_net ¦ chain-read-beside ¦ h.bytes[i as usize] = f.bytes[(14 + i) as usize]; ¦ h.bytes[i as usize] = f.bytes[(15 + i) as usize];
# A packet of one machine goes outside as another's.
rv_net ¦ chain-other-sender ¦ return from_machine(hw, layout, turns, lease, ways, fours, sixes, vm, 0x800, ¦ return from_machine(hw, layout, turns, lease, ways, fours, sixes, (vm + 1) % 64, 0x800,
# A machine goes outside that has no way there now.
rv_net ¦ chain-out-unasked ¦ if p.what == LED_OUT && ways.out >> vm & 1 != 0 { ¦ if p.what == LED_OUT {
# NAT has the card while the way over the uplink was begun.
rv_net ¦ chain-nat-begun ¦     let nat = hw_net_mac(hw) != 0 && wires.graph.uplink.mode == PRIVATE && wires.way.stage == WAY_SHUT;⏎    let outside = address(lease); ¦     let nat = hw_net_mac(hw) != 0 && wires.graph.uplink.mode == PRIVATE;⏎    let outside = address(lease);
# NAT has the card beside a bridge.
rv_net ¦ chain-nat-bridge ¦     let nat = hw_net_mac(hw) != 0 && wires.graph.uplink.mode == PRIVATE && wires.way.stage == WAY_SHUT;⏎    let outside = address(lease); ¦     let nat = hw_net_mac(hw) != 0 && wires.way.stage == WAY_SHUT;⏎    let outside = address(lease);
# The way outside through NAT follows the next machine's gate.
rv_net ¦ chain-nat-other-gate ¦         let stage = stage_of(hw, wires, vm);⏎        all.cards[vm as usize] = own_card(&wires.graph, vm); ¦         let stage = stage_of(hw, wires, (vm + 1) % 64);⏎        all.cards[vm as usize] = own_card(&wires.graph, vm);
# Whether a machine may send follows the next machine's gate.
rv_net ¦ chain-other-gate-sends ¦         let stage = stage_of(hw, wires, vm);⏎        if (wires.graph.ports ¦         let stage = stage_of(hw, wires, (vm + 1) % 64);⏎        if (wires.graph.ports
# A machine hears the others though its gate is shut.
rv_net ¦ chain-shut-hears ¦ stage == OPEN || stage == FRESH && configures(f, had, true, ¦ stage != FRESH || configures(f, had, true,
# A packet is led on to a machine whose gate is shut.
rv_net ¦ chain-led-to-shut ¦ if p.what == LED_ON && stage_of(hw, wires, p.to) == OPEN { ¦ if p.what == LED_ON {
# The firmware's card is given a frame that begins one byte later than the one that was made.
rv_net ¦ chain-return-beside ¦ return Frame { at: frame.at, len: frame.len, busy: true }; ¦ return Frame { at: frame.at + 1, len: frame.len, busy: true };
# The same after the private networks' turn.
rv_net ¦ chain-last-beside ¦ Frame { at: frame.at, len: frame.len, busy: switched || frame.busy } ¦ Frame { at: frame.at + 1, len: frame.len, busy: switched || frame.busy }
# One byte more goes outside than the machine sent.
rv_net ¦ chain-one-more ¦     Frame { at: e, len: total + 14, busy: true } ¦     Frame { at: e, len: total + 15, busy: true }
# On the private networks, any packet is taken for one of IPv4.
rv_net ¦ chain-private-kind ¦ fours, sixes, vm, kind_in(&f), &head_of(&f), len); ¦ fours, sixes, vm, kind_in(&original(hw, FROM_OUTSIDE + FRAME, len)), &head_of(&f), len);
# The question for the next hop's card does not say ratvisor's address.
rv_net ¦ chain-asks-as-nobody ¦ let h = arp(1, BROADCAST, mac, own, 0, ip % 0x1_0000_0000); ¦ let h = arp(1, BROADCAST, mac, 0, 0, ip % 0x1_0000_0000);
# The connections outside go on while the uplink is in doubt.
rv_net ¦ chain-doubt-connected ¦     hang_up(hw, lease, fours, sixes);⏎    nic_stop(hw) ¦     nic_stop(hw)
# With another address outside, the first connection stays.
rv_net ¦ chain-moved-first-stays ¦     if wires.outside != 0 {⏎        let mut n: u64 = 0; ¦     if wires.outside != 0 {⏎        let mut n: u64 = 1;
# The way outside through NAT is opened for the next machine, and not for the one that was asked about.
rv_net ¦ chain-any-gate-out ¦                 all.out = all.out | 1 << vm; ¦                 all.out = all.out | 1 << (vm + 1) % 64;
# The driver is told to send from the second byte of the frame on.
rv_net ¦ chain-give-beside ¦         if frame.at <= LIMIT && frame.len <= LIMIT - frame.at {⏎            nic_give(hw, frame.at, frame.len); ¦         if frame.at <= LIMIT && frame.len <= LIMIT - frame.at {⏎            nic_give(hw, (frame.at + 1) % 133632, frame.len);
# The private networks' frame is sent from the start of the buffer, with its right length.
rv_net ¦ ask-private-from-0 ¦             nic_give(hw, frame.at, frame.len);⏎        }⏎        if address(lease) != ip ¦             nic_give(hw, 0, frame.len);⏎        }⏎        if address(lease) != ip
# What a switch leads outside is sent from the start of the buffer, with its right length.
rv_net ¦ ask-switched-from-0 ¦     nic_give(hw, frame.at, frame.len);⏎} ¦     nic_give(hw, 0, frame.len);⏎}
# A frame for the uplink is sent from ten bytes before it.
rv_net ¦ ask-wire-from-before ¦ nic_give_wide(hw, FROM_INSIDE + FRAME, len, wires.way.generation) ¦ nic_give_wide(hw, FROM_INSIDE, len, wires.way.generation)
# The last byte of a frame for the uplink is not sent.
rv_net ¦ ask-wire-one-less ¦ nic_give_wide(hw, FROM_INSIDE + FRAME, len, wires.way.generation) ¦ nic_give_wide(hw, FROM_INSIDE + FRAME, len.saturating_sub(1), wires.way.generation)
# A frame for the uplink is sent for a generation that is not the way's.
rv_net ¦ ask-wire-any-generation ¦ nic_give_wide(hw, FROM_INSIDE + FRAME, len, wires.way.generation) ¦ nic_give_wide(hw, FROM_INSIDE + FRAME, len, 1)
# The last byte of a frame that a switch leads outside is not sent.
rv_net ¦ ask-switched-one-less ¦     nic_give(hw, frame.at, frame.len);⏎} ¦     nic_give(hw, frame.at, frame.len.saturating_sub(1));⏎}
# ratvisor's answer to who has its address is said to stand where the machines' frames are.
rv_net ¦ local-arp-other-place ¦     store(hw, e, &h);⏎    Frame { at: e, len: 60, busy: true }⏎}⏎⏎/// The answer to an ARP ¦     store(hw, e, &h);⏎    Frame { at: e + 2048, len: 60, busy: true }⏎}⏎⏎/// The answer to an ARP
# It answers for any address that somebody outside asks about.
rv_net ¦ local-arp-any-address ¦ if to_us && two(&asked, 20) == 1 { ¦ if two(&asked, 20) == 1 {
# It answers an answer, too.
rv_net ¦ local-arp-any-kind ¦ if to_us && two(&asked, 20) == 1 { ¦ if to_us && two(&asked, 20) <= 2 {
# Its answer over IPv6 is said to be a byte longer than what was written.
rv_net ¦ local-six-one-more ¦     Frame { at: e, len: 86, busy: true }⏎}⏎⏎/// Tells ¦     Frame { at: e, len: 87, busy: true }⏎}⏎⏎/// Tells
# It answers for any address that a neighbour asks about over IPv6.
rv_net ¦ local-six-any-address ¦ if same(who, own) || outside.high != 0 && same(who, outside) { ¦ if same(who, own) || outside.high != 0 {
# The question for an address is said to stand at the start of the buffer.
rv_net ¦ local-wish-from-0 ¦ Frame { at: e, len: 342, busy: true } ¦ Frame { at: 0, len: 342, busy: true }
# The question for a router is said to be longer than what was written.
rv_net ¦ local-seek-longer ¦ Frame { at: e, len: 70, busy: true } ¦ Frame { at: e, len: 342, busy: true }
# With no card, a step says that there is a frame to send.
rv_net ¦ last-no-card-sends ¦     if hw_net_mac(hw) == 0 {⏎        return nothing(false);⏎    }⏎    let busy = received ¦     if hw_net_mac(hw) == 0 {⏎        return Frame { at: FROM_INSIDE + FRAME, len: nothing(false).len + 60, busy: false };⏎    }⏎    let busy = received
# While the driver has no card, the step's frame is sent from another place.
rv_net ¦ last-other-place ¦         return net_step(hw, layout, turns, lease, ways, fours, sixes, received);⏎ ¦         return Frame { at: 0, len: net_step(hw, layout, turns, lease, ways, fours, sixes, received).len, busy: true };⏎
# While the card is a bridge's, the firmware's card is given a frame all the same.
rv_net ¦ last-not-nats ¦         return nothing(switched || busy); ¦         return Frame { at: 0, len: nothing(switched || busy).len + 60, busy: switched || busy };
# The card counts as NAT's by the first machine's gate, not by the way over the uplink.
rv_net ¦ last-way-begun ¦ let nat = hw_net_mac(hw) != 0 && wires.graph.uplink.mode == PRIVATE && wires.way.stage == WAY_SHUT;⏎    // Only NAT's ¦ let nat = hw_net_mac(hw) != 0 && wires.graph.uplink.mode == PRIVATE && wires.gates[0].stage == WAY_SHUT;⏎    // Only NAT's
# What goes on has the headers of what came from outside, not of the machine's frame that was decided about.
rv_net ¦ hand-other-headers ¦ kind_in(&f), &head_of(&f), len); ¦ kind_in(&f), &head_of(&original(hw, FROM_OUTSIDE + FRAME, len)), len);
# The type is not the frame's own.
rv_net ¦ hand-other-kind ¦     f.bytes[12] as u64 * 256 + f.bytes[13] as u64⏎ ¦     f.bytes[14] as u64 * 256 + f.bytes[15] as u64⏎
# All connections end when ratvisor gets its first address, for no change of one that it had.
rv_net ¦ reset-first-address ¦     if wires.outside != 0 {⏎        let mut n ¦     if now != 0 {⏎        let mut n
# They end although neither the address nor the network changed.
rv_net ¦ reset-no-change ¦     if now == wires.outside && (now == 0 || lease.mask == wires.mask) { ¦     if now == wires.outside && now == 0 {
# A connection from outside may take a place that is not one of its 16.
rv_net ¦ place-other-in ¦         let n = (start + i) % COUNT;⏎        let t = talks[n as usize];⏎        let used = times.used[i as usize];⏎        if t.what == what && t.there % 0x1_0000_0000 == ip {⏎            if  ¦         let n = (start + i * 16) % COUNT;⏎        let t = talks[n as usize];⏎        let used = times.used[i as usize];⏎        if t.what == what && t.there % 0x1_0000_0000 == ip {⏎            if 
# The search for one begins by the port outside, not by the address.
rv_net ¦ place-by-port ¦     let start = first_of(what, ip);⏎    let there = ip ¦     let start = first_of(what, port);⏎    let there = ip
# The same over IPv6: it may take a place that is not one of its 16.
rv_net ¦ place-other-in-six ¦         let n = (start + i) % COUNT;⏎        let t = talks[n as usize];⏎        let used = times.used[i as usize];⏎        if t.what == what && same(t.there, ip) {⏎            if  ¦         let n = (start + i * 16) % COUNT;⏎        let t = talks[n as usize];⏎        let used = times.used[i as usize];⏎        if t.what == what && same(t.there, ip) {⏎            if 
# A machine's own connection takes the first place of all when each is kept for a peer.
rv_net ¦ place-first-out ¦         return COUNT;⏎    }⏎    talks[oldest as usize] = Talk { ¦         return start;⏎    }⏎    talks[oldest as usize] = Talk {
# What comes from outside takes a connection's place, although no way in leads anywhere.
rv_net ¦ came-unled ¦     let n = answered(fours, &key, key_l4, error); ¦     let times = times_at(hw, CONNECTIONS, 0);⏎    let _ = connection(hw, fours, &times, 1024, from);⏎    let n = answered(fours, &key, key_l4, error);
# The frame that is asked about is not the one that goes on: it is read from where frames from outside are.
rv_net ¦ admit-other-frame ¦                 if passes(ways, vm, ways.cards[vm as usize], &f) { ¦                 if passes(ways, vm, ways.cards[vm as usize], &original(hw, FROM_OUTSIDE + FRAME, len)) {
# A machine that is new sends whatever it likes.
rv_net ¦ admit-new-as-all ¦     if !is_new(ways, vm) {⏎        return true;⏎    } ¦     if !is_new(ways, vm) || f.len != 0 {⏎        return true;⏎    }
# Nobody asks from which card a frame is.
rv_net ¦ admit-any-sender ¦     if !private_passes(f.len, kind_in(f), sender_in(f), mac) { ¦     if !private_passes(f.len, kind_in(f), mac, mac) {
# The card's address is read a byte further on.
rv_net ¦ admit-sender-beside ¦     let high = f.bytes[6] as u64 * 256 + f.bytes[7] as u64; ¦     let high = f.bytes[7] as u64 * 256 + f.bytes[8] as u64;
# A peer is noted without the port outside that it spoke to.
rv_net ¦ noted-without-port ¦                 if !note_in(hw, fours, &times, what, from, found % 0x1_0000) { ¦                 if !note_in(hw, fours, &times, what, from, 0) {
# The same over IPv6.
rv_net ¦ noted-without-port-six ¦                 if !note_in_six(hw, sixes, &times, what, from, found % 0x1_0000) { ¦                 if !note_in_six(hw, sixes, &times, what, from, 0) {
# What a peer sends over IPv6 is led in, and it is noted in a copy, which is lost (tools/net-switch.py: two_ways_six).
rv_net ¦ noted-in-a-copy-six ¦                 if !note_in_six(hw, sixes, &times, what, from, found % 0x1_0000) { ¦                 let mut copy = *sixes;⏎                if !note_in_six(hw, &mut copy, &times, what, from, found % 0x1_0000) {
# The same over IPv4.
rv_net ¦ noted-in-a-copy ¦                 if !note_in(hw, fours, &times, what, from, found % 0x1_0000) { ¦                 let mut copy = *fours;⏎                if !note_in(hw, &mut copy, &times, what, from, found % 0x1_0000) {
# A peer is noted under the port outside, not under its own.
rv_net ¦ noted-other-peer ¦ peer(&h, protocol, header, true), false) + CAME_IN; ¦ peer(&h, protocol, header, false), false) + CAME_IN;
# The same over IPv6.
rv_net ¦ noted-other-peer-six ¦ peer(&h, protocol, 40, true), false) + CAME_IN; ¦ peer(&h, protocol, 40, false), false) + CAME_IN;
# It is noted as a connection that the machine opened.
rv_net ¦ noted-as-own ¦ peer(&h, protocol, header, true), false) + CAME_IN; ¦ peer(&h, protocol, header, true), false) + 0 * CAME_IN;
# There is no place to note it over IPv6, and it is led in although nothing says by which way (waiting_tcp_six).
rv_net ¦ noted-nowhere-goes-on ¦         return false;⏎    }⏎    talks[oldest as usize] = TalkSix ¦         return true;⏎    }⏎    talks[oldest as usize] = TalkSix
# An answer to a peer leaves from the first way that leads there, whichever is noted.
rv_net ¦ back-by-first-way ¦             hw_word_put(hw, CONNECTIONS + n, seconds(hw) + 1);⏎            return port;⏎ ¦             hw_word_put(hw, CONNECTIONS + n, seconds(hw) + 1);⏎            return way_out(ways, vm, inner);⏎
# The same over IPv6.
rv_net ¦ back-by-first-way-six ¦             hw_word_put(hw, SIX_CONNECTIONS + n, seconds(hw) + 1);⏎            return port;⏎ ¦             hw_word_put(hw, SIX_CONNECTIONS + n, seconds(hw) + 1);⏎            return way_out(ways, vm, inner);⏎
# The way that a peer came by is gone, and its answer leaves as a connection of the machine's own.
rv_net ¦ back-gone-as-own-six ¦                 return NO_WAY;⏎            }⏎            hw_word_put(hw, SIX_CONNECTIONS ¦                 return 0;⏎            }⏎            hw_word_put(hw, SIX_CONNECTIONS
# Two ways lead there, no peer is noted, and it leaves by the first over IPv6.
rv_net ¦ back-two-by-first-six ¦     if forks(ways, vm, inner) { 0 } else { way_out(ways, vm, inner) }⏎}⏎⏎/// The connection for what a machine sends, as ¦     way_out(ways, vm, inner)⏎}⏎⏎/// The connection for what a machine sends, as
# No note is looked for over IPv6: every answer is a connection of the machine's own.
rv_net ¦ back-unasked-six ¦ there, false) + CAME_IN, to, port) };⏎    if way_port >= NO_WAY {⏎        return nothing(true);⏎    }⏎    let way = way_port != 0;⏎    let n = if way { 0 } else { open_six( ¦ there, false), to, port) };⏎    if way_port >= NO_WAY {⏎        return nothing(true);⏎    }⏎    let way = way_port != 0;⏎    let n = if way { 0 } else { open_six(
# Two ways are taken for one.
rv_net ¦ back-two-is-one ¦             if some {⏎                return true;⏎            } ¦             if some {⏎                return false;⏎            }
# A machine's own connection over IPv6 is put where one that came in would be looked for.
rv_net ¦ place-own-as-came-six ¦     let start = first_six(what, ip, host); ¦     let start = first_six(what, ip, 0);
# A private machine whose gate is shut is not: the next one is.
rv_net ¦ gate-private-shut-next ¦         } else if stage == SHUT {⏎            all.shut = all.shut | 1 << vm; ¦         } else if stage == SHUT {⏎            all.shut = all.shut | 1 << (vm + 1) % 64;
# One that is new is taken for one whose gate is open for all.
rv_net ¦ gate-private-new-next ¦             all.fresh = all.fresh | 1 << vm; ¦             all.fresh = all.fresh | 1 << (vm + 1) % 64;
# What comes from outside is led to a machine that is new.
rv_net ¦ gate-new-hears ¦     shut(ways, vm) || is_new(ways, vm) ¦     shut(ways, vm)
# With no card there is a frame to send, though there was no turn.
rv_net ¦ last-idle-sends ¦     if hw_net_mac(hw) == 0 {⏎        return nothing(false);⏎    }⏎    if !nic_works(hw) { ¦     if hw_net_mac(hw) == 0 {⏎        return Frame { at: FROM_INSIDE + FRAME, len: nothing(false).len + 60, busy: false };⏎    }⏎    if !nic_works(hw) {
# The same over IPv4, also where only one way leads there: another may, before the machine answers (waiting_tcp).
rv_net ¦ noted-nowhere-goes-on-four ¦         return false;⏎    }⏎    talks[oldest as usize] = Talk { ¦         return true;⏎    }⏎    talks[oldest as usize] = Talk {
# What comes in takes the place of a peer that still waits (waiting_tcp).
rv_net ¦ wait-given-to-another ¦ if what / CAME_IN % 2 == 1 { !kept_for(what, used, now) } ¦ if what / CAME_IN % 2 == 1 { now != 0 || !kept_for(what, used, now) }
# A peer is kept a second less than is promised.
rv_net ¦ wait-too-short ¦ const ONE_WAY: u64 = 120; ¦ const ONE_WAY: u64 = 119;
# The places are kept for the connections that the machines open, not for the peers.
rv_net ¦ wait-of-the-machines-own ¦ what / CAME_IN % 2 == 1 && (used > now || now - used < ONE_WAY) ¦ what / CAME_IN % 2 == 0 && (used > now || now - used < ONE_WAY)
# The peers are kept that do not wait any more.
rv_net ¦ wait-past-only ¦ what / CAME_IN % 2 == 1 && (used > now || now - used < ONE_WAY) ¦ what / CAME_IN % 2 == 1 && (used > now || now - used > ONE_WAY)
# For what comes in, two minutes have gone by at once.
rv_net ¦ wait-by-another-clock ¦ used < when && may_have(t.what, used, times.now) {⏎            when = used;⏎            oldest = n;⏎        }⏎        i += 1;⏎    }⏎    if oldest >= COUNT {⏎        return false;⏎    }⏎    talks[oldest as usize] = Talk { ¦ used < when && may_have(t.what, used, times.now + ONE_WAY) {⏎            when = used;⏎            oldest = n;⏎        }⏎        i += 1;⏎    }⏎    if oldest >= COUNT {⏎        return false;⏎    }⏎    talks[oldest as usize] = Talk {
# A connection that the machine opens takes the place of a peer that still waits (waiting_tcp).
rv_net ¦ wait-taken-by-its-own ¦             hw_word_put(hw, CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for( ¦             hw_word_put(hw, CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for(0 * 
# Whether a peer still waits is told from the time of the next place.
rv_net ¦ wait-other-places-time ¦             hw_word_put(hw, CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for( ¦             hw_word_put(hw, CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[((i + 1) % 16) as usize];⏎        if !kept_for(
# There is no place for a connection, and the packet leaves from the port after the last.
rv_net ¦ no-place-leaves ¦ open(hw, fours, vm, h, header, names, to) };⏎    if n >= COUNT { ¦ open(hw, fours, vm, h, header, names, to) };⏎    if n > COUNT {
# An answer to a peer's port 2000 is taken for a question for a name, so its note is not looked for.
rv_net ¦ names-other-port ¦ let names = asks(ways, vm, h, header);⏎    if names {⏎        to = lease.names % 0x1_0000_0000;⏎    } ¦ let names = asks(ways, vm, h, header) || there == 2000;⏎    if names {⏎        if there != 2000 {⏎            to = lease.names % 0x1_0000_0000;⏎        }⏎    }
# What is for another port of ratvisor's own is led to the name server.
rv_net ¦ names-any-port ¦ h.bytes[9] as u64, l4, false) == 53⏎} ¦ h.bytes[9] as u64, l4, false) <= 53⏎}
# One port of the peer is noted, and the machine sees another.
rv_net ¦ brought-other-port ¦                 let mut new = Head { bytes: h.bytes };⏎                turn(&mut new, protocol, header, false, own_of(ways, vm), found ¦                 let mut new = Head { bytes: h.bytes };⏎                if protocol == TCP {⏎                    turn_two(&mut new, header, header + 16, 2001);⏎                } else {⏎                    turn_two(&mut new, header, header + 6, 2001);⏎                }⏎                turn(&mut new, protocol, header, false, own_of(ways, vm), found
# One address of the peer is noted, and the machine sees another.
rv_net ¦ brought-other-address ¦                 let mut new = Head { bytes: h.bytes };⏎                turn(&mut new, protocol, header, false, own_of(ways, vm), found ¦                 let mut new = Head { bytes: h.bytes };⏎                set_two(&mut new, 12, 2001);⏎                turn(&mut new, protocol, header, false, own_of(ways, vm), found
# The same over IPv6.
rv_net ¦ wait-by-another-clock-six ¦ used < when && may_have(t.what, used, times.now) {⏎            when = used;⏎            oldest = n;⏎        }⏎        i += 1;⏎    }⏎    if oldest >= COUNT {⏎        return false;⏎    }⏎    talks[oldest as usize] = TalkSix ¦ used < when && may_have(t.what, used, times.now + ONE_WAY) {⏎            when = used;⏎            oldest = n;⏎        }⏎        i += 1;⏎    }⏎    if oldest >= COUNT {⏎        return false;⏎    }⏎    talks[oldest as usize] = TalkSix
# The same over IPv6.
rv_net ¦ wait-taken-by-its-own-six ¦             hw_word_put(hw, SIX_CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for( ¦             hw_word_put(hw, SIX_CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for(0 * 
# The same over IPv6.
rv_net ¦ wait-other-places-time-six ¦             hw_word_put(hw, SIX_CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[i as usize];⏎        if !kept_for( ¦             hw_word_put(hw, SIX_CONNECTIONS + n, times.now);⏎            return n;⏎        }⏎        let used = times.used[((i + 1) % 16) as usize];⏎        if !kept_for(
# The same over IPv6.
rv_net ¦ no-place-leaves-six ¦ open_six(hw, sixes, vm, h, names, to, from.low) };⏎    if n >= COUNT { ¦ open_six(hw, sixes, vm, h, names, to, from.low) };⏎    if n > COUNT {
# The same over IPv6.
rv_net ¦ names-other-port-six ¦ let names = asks_six(h);⏎    if names {⏎        to = link.names;⏎    } ¦ let names = asks_six(h) || there == 2000;⏎    if names {⏎        if there != 2000 {⏎            to = link.names;⏎        }⏎    }
# The same over IPv6.
rv_net ¦ names-any-port-six ¦ h.bytes[6] as u64, 40, false) == 53⏎} ¦ h.bytes[6] as u64, 40, false) <= 53⏎}
# An answer to a peer goes to the name server.
rv_net ¦ names-always-there ¦     if names {⏎        to = lease.names % 0x1_0000_0000;⏎    } ¦     if names || !names {⏎        to = lease.names % 0x1_0000_0000;⏎    }
# The machine's question goes to where it says, which is ratvisor itself, and not to the name server.
rv_net ¦ names-led-to-router ¦     if names {⏎        to = lease.names % 0x1_0000_0000;⏎    } ¦     if names {⏎        to = lease.router % 0x1_0000_0000;⏎    }
# Any address that ends in ::1 is taken for ratvisor's own.
rv_net ¦ names-any-network-six ¦ to.low == 1 && (to.high == from.high || to.high == LINK_LOCAL) && peer ¦ to.low == 1 && (to.high == to.high || to.high == LINK_LOCAL) && peer
# The same over IPv6.
rv_net ¦ brought-other-port-six ¦                 let mut new = Head { bytes: h.bytes };⏎                turn_six(&mut new, protocol, false, own, found ¦                 let mut new = Head { bytes: h.bytes };⏎                if protocol == TCP {⏎                    turn_two(&mut new, 40, 40 + 16, 2001);⏎                } else {⏎                    turn_two(&mut new, 40, 40 + 6, 2001);⏎                }⏎                turn_six(&mut new, protocol, false, own, found
# The same over IPv6.
rv_net ¦ brought-other-address-six ¦                 let mut new = Head { bytes: h.bytes };⏎                turn_six(&mut new, protocol, false, own, found ¦                 let mut new = Head { bytes: h.bytes };⏎                set_two(&mut new, 8, 2001);⏎                turn_six(&mut new, protocol, false, own, found
# For which binding a machine's ways in were made is forgotten in the middle of a run.
rv_net ¦ bound-forgotten ¦         let cut = link_down(hw, vm); ¦         wires.bound[vm as usize] = 0;⏎        let cut = link_down(hw, vm);
# The private networks run with the ways as they were given, not with those that the gates leave.
rv_net ¦ run-given-ways ¦     let frame = net_run(hw, layout, turns, lease, &now, fours, sixes, received); ¦     let frame = net_run(hw, layout, turns, lease, ways, fours, sixes, received);
# The driver writes down another place in the buffer than it was asked for.
rv_nic ¦ ask-nic-notes-other-place ¦     write_down(hw, place, from, len, role, generation); ¦     write_down(hw, place, to, len, role, generation);
# A frame of a switch's is noted as NAT's.
rv_nic ¦ ask-nic-notes-as-nat ¦     send(hw, from, len, SWITCH, generation); ¦     send(hw, from, len, NAT, generation);
# The driver says that it does not have a frame that it was asked for.
rv_nic ¦ ask-nic-sent-untold ¦     send(hw, from, len, SWITCH, generation);⏎    true ¦     send(hw, from, len, SWITCH, generation);⏎    false
# Outside the proofs: from where the copy for the card is made, for the contract of the primitive that copies does not say it (Astra's accepted limit).
~rv_nic ¦ ask-nic-copies-from-0 ¦     hw_buffer_copy(hw, from, to, len); ¦     hw_buffer_copy(hw, 0, to, len);
# Outside the proofs: that the command asks `may_start`, whose own contract is proved. A suspended machine starts, or one that a change is about.
~rv_shell ¦ start-unasked ¦         if !may_start(hw, &shell.vms, disks, vm) { ¦         if false {
# Outside the proofs: gates. The start itself does not open the gate, so the machine's first frames are lost.
~rv_shell ¦ start-gate-late ¦     let_through(wires, number, next_owner(vms.owner[slot]), forgotten, OPEN); ¦
# Outside the proofs: gates. After a start that failed the gate stays as it was opened for it.
~rv_shell ¦ start-stuck-open ¦     wires.gates[slot].stage = SHUT;⏎    if status == STUCK { ¦     if status == STUCK {
# Outside the proofs: which command is refused. A suspended machine's cable is taken out.
~rv_shell ¦ net-sealed-changed ¦ cmd, busy, sealed_ones(disks), forwarded( ¦ cmd, busy, 0, forwarded(
# Outside the proofs: gates. One opens although the connections of whoever was there before were not ended.
~rv_shell ¦ start-unforgotten ¦     if forgotten && !place_held(wires, vm) { ¦     if !place_held(wires, vm) {
# `vm start` is let through for a machine that the inventory has as suspended.
rv_shell ¦ may-start-suspended ¦     if bank[at + 6] != 0 {⏎        put_text(hw, b"not started: it is ¦     if false {⏎        put_text(hw, b"not started: it is
# The same for one that an unfinished change is about.
rv_shell ¦ may-start-pending ¦     if bank[12] != 0 && (bank[16] == vm + 1 || bank[19] == vm + 1) { ¦     if bank[12] != 0 && bank[16] == vm + 1 {
# The graph in use is not the one that was checked: the new one is left out.
rv_shell ¦ follow-graph-stays ¦     graph_put(&mut shell.wires.graph, &shell.trial);⏎    // `all_good` ¦     // `all_good`
# Outside the proofs: that a drive which does not answer is asked. `system boot` leaves without knowing that what was written is kept. The compiled test (`tools/test-regress.sh`)
# has a drive that does not answer, and sees that the disk is booted all the same.
~rv_shell ¦ boot-unflushed ¦     if !disks.volumes.usable && !disks.volumes.mounted && disks.volumes.seal.area == 0 {⏎        return true; ¦     if !disks.volumes.usable || !disks.volumes.mounted || disks.volumes.seal.area == 0 {⏎        return true;
# Outside the proofs: which card there is. An uplink goes on with another card than the one that its inventory names.
~rv_shell ¦ uplink-other-card ¦ disks.volumes.work.graph[6220] != profile_now(hw) { ¦ false {

# ---- what the review of C1 asked for, and the checks that came of it (C2)

# A part of a record is given though the place is parked for another job.
rv_vm ¦ c1r-export-not-parked ¦ job != 0 && own(local, slot, OWN_PARKED) == job && order != 0 ¦ job != 0 && own(local, slot, OWN_PARKED) != 0 && order != 0
# A record is put into a place where a machine runs.
rv_vm ¦ c1r-import-into-any-place ¦ } else if own(local, slot, OWN_ORDER) != 0 || own(local, slot, OWN_PARKED) != 0 || hw_given ¦ } else if own(local, slot, OWN_PARKED) != 0 || hw_given
# or where one is parked;
rv_vm ¦ c2-import-over-parked ¦ } else if own(local, slot, OWN_ORDER) != 0 || own(local, slot, OWN_PARKED) != 0 || hw_given ¦ } else if own(local, slot, OWN_ORDER) != 0 || hw_given
# Outside the proofs: or where one was given and is not taken yet (only the shell's processor knows what that word is). test-regress.sh sees it.
~rv_vm ¦ c2-import-over-given ¦ || own(local, slot, OWN_PARKED) != 0 || hw_given(hw, cpu, slot) != 0 { ¦ || own(local, slot, OWN_PARKED) != 0 || hw_given(hw, cpu, (slot + 1) % 16) != 0 {
# Outside the proofs: an interrupt that was posted and not taken yet is not in the record (what is posted is in no contract). test-regress.sh sees it.
~rv_vm ¦ c1r-export-no-gather ¦     take_sipi(hw, local, saved, slot, vm, k);⏎    gather(hw, local, slot, vm, k);⏎    alarm(local, slot, mail(hw, k, MAIL_TIME)); ¦     take_sipi(hw, local, saved, slot, vm, k);⏎    gather(hw, local, slot, vm, (k + 1) % 64);⏎    alarm(local, slot, mail(hw, k, MAIL_TIME));
# A place that is new has a counter that is not the cold one.
rv_vm ¦ c1r-fresh-place-any-clock ¦     set_own(local, slot, OWN_CLOCK, COLD_CLOCK);⏎    set_own(local, slot, OWN_PRIORITY, 0);⏎    set_own(local, slot, OWN_SPURIOUS, 0xff);⏎} ¦     set_own(local, slot, OWN_CLOCK, 0x1234_5678);⏎    set_own(local, slot, OWN_PRIORITY, 0);⏎    set_own(local, slot, OWN_SPURIOUS, 0xff);⏎}
# The registers of a record are put in while those of the place may be in the processor.
# (The written proof names hw_fresh, so this counts as killed by names only. With that proof written for the changed code, what fails is
# that the place is not loaded.)
rv_vm ¦ c1r-hand-in-no-fresh ¦     hw_fresh(hw);⏎    hw_slot_in(hw, config, slot, on, &words); ¦     hw_slot_in(hw, config, slot, on, &words);⏎    hw_fresh(hw);
# A part is taken out of its turn,
rv_vm ¦ c2-part-any-turn ¦ && stage.next == part⏎ ¦ && stage.next != PART_NONE⏎
# or one of another job,
rv_vm ¦ c2-part-any-job ¦ job != 0 && stage.job == job && ¦ job != 0 && stage.job != 0 &&
# or one of another place.
rv_vm ¦ c2-part-any-place ¦ && stage.whose == 1 + vm + 0x100 * (k + 0x100 * slot) && ¦ && stage.whose != 0 &&
# After the profile the first part that comes in is the one with the vectors' end.
rv_vm ¦ c2-part-order ¦         if out { PART_OUT } else { PART_IN + 1 } ¦         if out { PART_OUT } else { PART_IN + 2 }
# A place that a processor still holds is given a record.
rv_vm ¦ c2-held-place ¦     let free = hw_held(hw, slot) == 0; ¦     let free = hw_held(hw, slot) != 7;
# Outside the proofs: a processor takes the job's profile though it is not its own (the contract says what the profile fits, not whose it is). test-regress.sh sees it.
~rv_vm ¦ c2-profile-not-mine ¦     profile_same(heard, &here) && profile_check(heard) ¦     profile_check(heard)
# A profile that nothing checked.
rv_vm ¦ c2-profile-unfit ¦     profile_same(heard, &here) && profile_check(heard) ¦     profile_same(heard, &here)
# Outside the proofs: a job takes away what is parked for another. test-regress.sh sees it.
~rv_vm ¦ c2-forget-stranger ¦         if free && kept_for(local, slot, vm, k, job) { ¦         if free {
# Outside the proofs: a job is over before its processors say so (mailbox words are in no contract). test-regress.sh sees it.
~rv_vm ¦ c2-forgo-no-wait ¦ (hw_word_get(hw, CPU_AT + cpu) == AT_FIRMWARE || exchange(hw, k, PART_FORGET)); ¦ (hw_word_get(hw, CPU_AT + cpu) == AT_FIRMWARE || exchange(hw, k, PART_FORGET) || true);
# Outside the proofs: a call that nobody answered yet counts as over. test-regress.sh sees it.
~rv_vm ¦ c2-call-never-open ¦     who != 0 && mail(hw, k, MAIL_CALL) != mail(hw, k, MAIL_DONE)⏎ ¦     who == 0 && mail(hw, k, MAIL_CALL) != mail(hw, k, MAIL_DONE)⏎
# Outside the proofs: a machine is asked to stand still while one of its processors does not have it yet. test-regress.sh sees it.
~rv_vm ¦ c2-park-before-there ¦         if cpu < VCPU_THERE || place_with ¦         if place_with
# The end of the event that was under way is not kept.
rv_vm ¦ c2-event-not-noted ¦ if under_way { vectoring % 0x1_0000_0000 } else { 0 } ¦ if under_way { 0 } else { 0 }
# Outside the proofs: the record has no event though one was under way. test-regress.sh sees it.
~rv_vm ¦ c2-event-not-told ¦         own(local, slot, OWN_EVENT)⏎    } else if !on { ¦         0⏎    } else if !on {
# A field goes out as the one after it,
rv_vm ¦ c2-out-next-field ¦ saved.fields[(slot * 51 + (i - 18)) as usize]⏎    } else if i == 69 ¦ saved.fields[((slot * 51 + (i - 17)) % 816) as usize]⏎    } else if i == 69
# a word of the vector state,
rv_vm ¦ c2-out-next-vector ¦             words[(i - 499) as usize]⏎ ¦             words[(i - 500) as usize]⏎
# or a word of the place's own.
rv_vm ¦ c2-out-wrong-own ¦         OWN_TIMER + (i - 72)⏎ ¦         OWN_TIMER + (77 - i)⏎
# The registers come in one place further on.
rv_vm ¦ c2-in-next-register ¦         set_register(saved, slot, i - 2, value); ¦         set_register(saved, slot, (i - 1) % 16, value);
# The last word of a record is not put in.
rv_vm ¦ c2-in-one-short ¦     while i < 88 {⏎        set_value( ¦     while i < 87 {⏎        set_value(
# A machine's state is taken that no processor would enter, as its segments do not go together.
rv_state ¦ c2-entry-unchecked ¦  && segments_fit(r) && entry_fits(r)⏎ ¦  && segments_fit(r)⏎
# A record of a first processor that nobody can start.
rv_state ¦ c2-first-not-started ¦         return k != 0 && flags == 1 ¦         return flags == 1
# A data segment that is not marked accessed.
rv_state ¦ c2-data-not-accessed ¦ rights / 0x10 % 2 == 1 && rights % 2 == 1 && ( ¦ rights / 0x10 % 2 == 1 && (
# The number of an owner that comes after the last one is one that was used.
rv_vm ¦ c1-owner-wraps ¦     if generation == 0xffff_ffff_ffff_ffff { 0 } else { generation + 1 } ¦     if generation == 0xffff_ffff_ffff_ffff { 1 } else { generation + 1 }
# A new owner has the number of the one before.
rv_vm ¦ c1-owner-same-number ¦     if generation == 0xffff_ffff_ffff_ffff { 0 } else { generation + 1 } ¦     if generation == 0xffff_ffff_ffff_ffff { 0 } else { generation }
# A new owner's status is written among the first of its words, before the rest is there.
rv_vm ¦ c1-owner-asks-early ¦ if word == OWNER_STATUS || word == OWNER_CHALLENGE ¦ if word == OWNER_CHALLENGE
# What is beyond the save area is not looked at, but for one value.
rv_vm ¦ c1-tail-unchecked ¦     while at < 525 {⏎        if words[at as usize] != 0 { ¦     while at < 525 {⏎        if words[at as usize] == 1 {
# The save area is taken to be a page long.
rv_vm ¦ c1-tail-by-page ¦     let size = id[2] as u64;⏎    (if ¦     let size: u64 = 4096;⏎    (if
# A DR6 that the processor would change.
rv_vm ¦ c1-dr6-unchecked ¦     if words[5] & ones != ones || bit(words[5], 12) { ¦     if words[5] & ones == 1 || bit(words[5], 12) {
# SPEC_CTRL is put in though the processor has none.
rv_vm ¦ c1-spec-without-register ¦     if bit(has, 26) { 1 + if bit(has, 27) ¦     if bit(has, 27) { 1 + if bit(has, 27)
# Each window of a copied machine's memory is the first one again.
rv_vm ¦ c2-copy-first-window ¦     hw_vm_window(hw, layout, from, from_base, size, at, words, len, false); ¦     hw_vm_window(hw, layout, from, from_base, size, 0, words, len, false);
# The copy is written over what it was copied from.
rv_vm ¦ c2-copy-onto-source ¦     hw_vm_window(hw, layout, to, to_base, size, at, words, len, true); ¦     hw_vm_window(hw, layout, from, from_base, size, at, words, len, true);
# ---- after the reviews of wave 2 (G3)
# A drive that fails leaves the way over the uplink open.
rv_shell ¦ doubt-stays-open ¦     if unavailable(disks) && stage != WAY_SHUT && stage != WAY_DOUBT { ¦     if false && stage != WAY_SHUT && stage != WAY_DOUBT {
# A way that waits for its cable is left as it is, and opens once that is in.
rv_shell ¦ doubt-waits-on ¦     if unavailable(disks) && stage != WAY_SHUT && stage != WAY_DOUBT { ¦     if unavailable(disks) && stage != WAY_SHUT && stage != WAY_DOUBT && stage != WAY_WAITS {
# The way is not shut while a job goes on, though that waits for the drive.
rv_shell ¦ doubt-after-the-job ¦     shut_in_doubt(hw, shell, disks, fours, sixes);⏎    if unavailable(disks) { ¦     if shell.job.kind == 0 {⏎        shut_in_doubt(hw, shell, disks, fours, sixes);⏎    }⏎    if unavailable(disks) {
# An inventory that could not be read again counts as known if the drive had said which it was.
rv_shell ¦ doubt-forgets-the-seal ¦ !v.usable && !v.mounted && (v.seal.area != 0 || v.closed >= DAMAGED && v.closed <= OTHER_MEDIUM) ¦ !v.usable && !v.mounted && (v.closed >= DAMAGED && v.closed <= OTHER_MEDIUM)
# A drive that fails in a machine's turn at it shuts the way only after the frames have moved.
ratvisor ¦ doubt-after-the-frames ¦             shut_in_doubt(hw, shell, disks, fours, sixes);⏎ ¦             if request.kind != 0 {⏎                shut_in_doubt(hw, shell, disks, fours, sixes);⏎            }⏎
# A machine without a volume is not copied without an inventory: it is told as done.
rv_shell ¦ bare-clone-not-made ¦         return clone_bare(hw, vms, trial, graph, disks, number, lo, hi); ¦         return DONE;
# The copy of a machine without a disk has the partition for its number.
rv_shell ¦ bare-clone-has-partition ¦     take_volume(disks, hw, new as u64);⏎    set_bare(disks, hw, new as u64, true); ¦     take_volume(disks, hw, new as u64);⏎    set_bare(disks, hw, new as u64, false);
# The copy has a volume that a machine with its number had.
rv_shell ¦ bare-clone-old-volume ¦     take_volume(disks, hw, new as u64);⏎ ¦     take_volume(disks, hw, number);⏎
# The copy's port is another one, and it is told as made.
rv_shell ¦ clone-other-port ¦ edit_inherit(trial, 0, number, new as u64, turned(card_mac(new as u64))) ¦ edit_inherit(trial, 0, 0, new as u64, turned(card_mac(new as u64)))
# The copy has the card of the machine that it is a copy of.
rv_shell ¦ clone-same-card ¦ edit_inherit(trial, 0, number, new as u64, turned(card_mac(new as u64))) ¦ edit_inherit(trial, 0, number, new as u64, turned(card_mac(number)))
# The copy is there, though it could not have the port.
rv_shell ¦ clone-port-refused ¦     if edit_inherit(trial, 0, number, new as u64, turned(card_mac(new as u64))) != DONE {⏎        remove(vms, new); ¦     if edit_inherit(trial, 0, number, new as u64, turned(card_mac(new as u64))) != DONE {
# The graph with the copy's port is not put in force.
rv_shell ¦ bare-clone-port-forgotten ¦     graph_put(graph, trial);⏎    forget(hw, new as u64);⏎    take_volume( ¦     graph_put(trial, graph);⏎    forget(hw, new as u64);⏎    take_volume(
# The same for a copy with a volume.
rv_shell ¦ clone-port-forgotten ¦     graph_put(graph, trial);⏎    forget(hw, new as u64);⏎    set_bare( ¦     graph_put(trial, graph);⏎    forget(hw, new as u64);⏎    set_bare(
# A BUILD begins with only one generation left after it: if it is given up, it stays pending for good.
rv_area ¦ area-build-strands ¦ if pending == BUILD { 2 } ¦ if pending == BUILD { 1 }
# A CLEAN is the last generation, and stays pending for good.
rv_area ¦ area-clean-strands ¦ else if pending == CLEAN { 1 } else ¦ else if pending == CLEAN { 0 } else
# No generation comes after the one before the last.
rv_area ¦ area-last-generation ¦ else if pending == CLEAN { 1 } else { 0 })⏎} ¦ else { 1 })⏎}
# What is pending in the inventory that is selected is looked at, and not what the next one has.
rv_area ¦ area-room-of-the-old ¦ !leaves_room(volumes.seal.generation, volumes.work.draft[12]) ¦ !leaves_room(volumes.seal.generation, volumes.work.graph[12])
# A copy that the inventory refuses waits for the drive, for good.
rv_shell ¦ job-refused-waits ¦     if went == LOST_DRIVE {⏎        return NOT_ANSWERED;⏎    }⏎    if phase < PUBLISH { ¦     if went == LOST_DRIVE || job.kind == JOB_COLD && phase == PUBLISH {⏎        return NOT_ANSWERED;⏎    }⏎    if phase < PUBLISH {
# What was made for it stays, and the inventory goes on saying that it is being made.
rv_shell ¦ job-refused-stays ¦ job.kind == JOB_COLD && phase == 8 && task.why != 0; ¦ job.kind == JOB_COLD && phase == 9 && task.why != 0;
# Every switch is what the first row says.
rv_shell ¦ graph-switch-one-row ¦ graph.switches[i] = switch_from(&row_at(bank, 4160 + i * 64)); ¦ graph.switches[i] = switch_from(&row_at(bank, 4160));
# Each gateway is what the row after its own says.
rv_shell ¦ graph-gateway-next-row ¦ let row = row_at(bank, 4672 + i * 64); ¦ let row = row_at(bank, 4672 + (i + 1) % 16 * 64);
# The width of a gateway's network is looked for in the next word of its row.
rv_shell ¦ graph-gateway-other-word ¦ fits = fits && (row[0] == 0 || row[3] == 24); ¦ fits = fits && (row[0] == 0 || row[4] == 24);
# The uplink is read from the sector before its own.
rv_shell ¦ graph-uplink-other-row ¦ graph.uplink = uplink_from(&row_at(bank, 6208)); ¦ graph.uplink = uplink_from(&row_at(bank, 6144));
# Every machine without a card address of its own gets the first place's.
rv_shell ¦ graph-port-first-card ¦ port.mac = turned(card_mac(vm as u64)); ¦ port.mac = turned(card_mac(0));
# ---- C3: the clone of a machine that runs.
# The copy's memory comes from one window further on.
rv_vm ¦ c3-window-next ¦ fork.to_base, fork.size, done + n * 0x8000, window, 4096); ¦ fork.to_base, fork.size, done + (n + 1) % 4 * 0x8000, window, 4096);
# A step copies three windows of its four, and says that all are there.
rv_vm ¦ c3-window-few ¦     while n < 4 {⏎        copy_window(hw, layout, fork.from, ¦     while n < 3 {⏎        copy_window(hw, layout, fork.from,
# The copy is made the other way round: over the machine's own memory.
rv_vm ¦ c3-window-back ¦         copy_window(hw, layout, fork.from, fork.from_base, fork.to, fork.to_base, ¦         copy_window(hw, layout, fork.to, fork.to_base, fork.from, fork.from_base,
# It is copied while the machine may still run.
rv_vm ¦ c3-copy-unparked ¦ || fork.size - done < FORK_BYTES || !parked(hw, fork.from, fork.job) { ¦ || fork.size - done < FORK_BYTES || !parked(hw, fork.to, fork.job) {
# It says that all is copied when there is still a step to go.
rv_vm ¦ c3-copy-ends-early ¦     if done >= fork.size {⏎        return FORK_DONE; ¦     if done + FORK_BYTES >= fork.size {⏎        return FORK_DONE;
# What is taken back goes on before the copy is known to be stopped.
rv_vm ¦ c3-back-copy-runs ¦         if !stop(hw, fork.to) {⏎            return FORK_WAITS;⏎        }⏎        fork.at = 1; ¦         let _ = stop(hw, fork.to);⏎        fork.at = 1;
# The machine goes on in the same step in which the copy is stopped, and nobody was asked whether it still runs.
rv_vm ¦ c3-back-at-once ¦         fork.at = 1;⏎        return FORK_MORE;⏎    }⏎    if fork.at == 1 { ¦         fork.at = 1;⏎    }⏎    if fork.at == 1 {
# The machine goes on instead of its copy, which is told as begun.
rv_vm ¦ c3-go-other-first ¦     let vm = if fork.at < 2 { fork.to } else { fork.from }; ¦     let vm = if fork.at < 2 { fork.from } else { fork.to };
# A place next to the one that was found free is kept.
rv_vm ¦ c3-place-beside ¦     1 + slot + 16 * cpu ¦     2 + slot + 16 * cpu
# The working memory is not wiped to its end: a part of a machine's memory stays.
rv_vm ¦ c3-wipe-short ¦     while i < 16384 { ¦     while i < 16383 {
# A held place is let go although the job has the machine there.
rv_shell ¦ c3-held-let-go ¦         if !runs && !its {⏎            release( ¦         if !runs {⏎            release(
# A place that the job has is opened, as its machine counts as running.
rv_shell ¦ c3-held-opened ¦         if runs && !its && !place_held( ¦         if runs && !place_held(
# Only the machine that is copied counts as the job's, not the copy.
rv_shell ¦ c3-stands-not-copy ¦ job.kind <= JOB_FORK && (vm + 1 == job.source || vm + 1 == job.target) ¦ job.kind <= JOB_FORK && (vm + 1 == job.source || vm + 1 == job.source)
# The copy's gate is open for all from its first instruction.
rv_shell ¦ c3-open-for-all ¦     let_through(wires, to, owner, forgotten, FRESH); ¦     let_through(wires, to, owner, forgotten, OPEN);
# The gate that is opened for the copy is the machine's own.
rv_shell ¦ c3-open-the-others ¦     let_through(wires, to, owner, forgotten, FRESH); ¦     let_through(wires, task.source % 64, owner, forgotten, FRESH);
# The copy came up although its guest said something else, or nothing.
rv_shell ¦ c3-up-unsaid ¦     said_to(said, to, asked) == SAID_DONE && rv_net::settle(hw, wires, to) ¦     said_to(said, to, asked) != SAID_READY && rv_net::settle(hw, wires, to)
# A guest that only said `ready` counts as done.
rv_shell ¦ c3-up-ready ¦     said_to(said, to, asked) == SAID_DONE && rv_net::settle(hw, wires, to) ¦     said_to(said, to, asked) == SAID_READY && rv_net::settle(hw, wires, to)
# The job tells of a clone that came up although its gate did not open.
rv_shell ¦ c3-up-shut ¦         if comes_up(hw, wires, to as u64, &task.heard, task.asked) { ¦         if comes_up(hw, wires, to as u64, &task.heard, task.asked) || said_to(&task.heard, to as u64, task.asked) == SAID_DONE {
# The copy is marked as stopped before the processors say that they left it.
rv_shell ¦ c3-undo-marked-early ¦     if task.fork.at != 0 && vms.state[to] == RUNNING {⏎        mark(vms, to, STOPPED); ¦     if vms.state[to] == RUNNING {⏎        mark(vms, to, STOPPED);
# A machine whose power was cut goes on from the cut.
rv_shell ¦ c3-undo-thaws-stopped ¦         return if vms.state[from] == RUNNING { fork_back(hw, &mut task.fork) } else { FORK_DONE }; ¦         return if vms.state[from] != ABSENT { fork_back(hw, &mut task.fork) } else { FORK_DONE };
# The copy's processors are let go although the table has it as stopped.
rv_shell ¦ c3-go-stopped ¦     if vms.state[to] != RUNNING && task.fork.at < 2 { ¦     if vms.state[to] == ABSENT && task.fork.at < 2 {
# Its memory is written while it counts as running.
rv_shell ¦ c3-copy-into-running ¦         if vms.state[to] != STOPPED || hw_vm_long(hw, from as u64) ¦         if vms.state[to] == ABSENT || hw_vm_long(hw, from as u64)
# The memory that it writes to is what the job noted, whatever the table says.
rv_shell ¦ c3-copy-base-unasked ¦         || task.fork.to_base != vms.base[to] * 0x10_0000 || ¦         ||
# A machine that a clone was to copy, and that did not leave its processors, is told as stopped.
rv_shell ¦ c3-power-stuck ¦     if !quiet || !rv_vm::stop(hw, vm) {⏎        put_text(hw, b"not stopped ¦     if !quiet || vm >= 64 {⏎        put_text(hw, b"not stopped
# `vm stop` is let through for any job.
rv_shell ¦ c3-power-any-job ¦     if shell.job.kind == 0 || shell.job.kind > JOB_FORK || shell.job.phase != BLOCKED {⏎        return false; ¦     if shell.job.kind == 0 || shell.job.kind > 64 || shell.job.phase != BLOCKED {⏎        return false;
# The next question has the number of the last one, so an old answer is one to it.
rv_shell ¦ c3-question-again ¦     if drawn != before { drawn } else if ¦     if drawn == before { drawn } else if
# A question to a guest is over as it is asked: the time that it began is taken from an earlier one.
rv_shell ¦ c3-late-at-once ¦         task.since = now | 1;⏎        return false; ¦         task.since = now | 1;⏎        return now.wrapping_sub(task.since) / (hw_tsc_khz(hw) % 0x1_0000_0000 + 1) >= ms;
# rv_net lets a place go that is another one.
rv_net ¦ c3-release-other ¦         wires.held = wires.held ^ 1 << vm % 64;⏎    }⏎}⏎⏎/// Opens the gate of a clone ¦         wires.held = wires.held ^ 1 << (vm + 1) % 64;⏎    }⏎}⏎⏎/// Opens the gate of a clone
# The gate that opens as a clone has its addresses is another machine's.
rv_net ¦ c3-settle-other ¦     wires.gates[(vm % 64) as usize].stage = OPEN;⏎    true ¦     wires.gates[((vm + 1) % 64) as usize].stage = OPEN;⏎    true
# Outside the proofs: shared words, which no contract sees. A new occupant's words take away what the parking noted of the place, and so its closed gate
# (the compiled test's `a place that a job has` sees it).
~rv_shell ¦ c3-place-takes-parking ¦ const OWNER_WORDS: u64 = 48; ¦ const OWNER_WORDS: u64 = 64;
# Outside the proofs: shared words. Room is made after a machine was parked, so one that has none is stood still for nothing (compiled: `nothing else has room`).
~rv_vm ¦ c3-reserve-while-parked ¦     if generation == 0 || job_busy(hw) || hw_word_get(hw, owner_at(vm, OWNER_GATE)) != 0 {⏎        return NO_ANSWER; ¦     if generation == 0 || hw_word_get(hw, owner_at(vm, OWNER_GATE)) != 0 {⏎        return NO_ANSWER;
# Outside the proofs: shared words. An import is asked for while an export is not answered (compiled: `nor is a place told to wait`).
~rv_vm ¦ c3-adopt-over-call ¦         || outstanding(hw) || mail(hw, k, MAIL_JOB) != 0⏎ ¦         || mail(hw, k, MAIL_JOB) != 0⏎
# Outside the proofs: shared words. The mailbox that the copy gets is still the machine's (compiled: `nobody waits for a record while its mailbox is the machine's`).
~rv_vm ¦ c3-adopt-taken-mailbox ¦         || outstanding(hw) || mail(hw, k, MAIL_JOB) != 0⏎ ¦         || outstanding(hw)⏎
# Outside the proofs: shared words. A later job of the same boot gets no mailbox (compiled: `a mailbox that a machine went on with is nobody's`).
~rv_vm ¦ c3-adopt-later-refused ¦     if code != 0 && !outstanding(hw) && mail_free(hw, k) && mail(hw, k, MAIL_JOB) != generation {⏎ ¦     if false && code != 0 && !outstanding(hw) && mail_free(hw, k) && mail(hw, k, MAIL_JOB) != generation {⏎
# Outside the proofs: shared words. A mailbox that somebody waits in is taken away (compiled: `one in which somebody still waits is not taken`).
~rv_vm ¦ c3-adopt-waiting-mailbox ¦     if code != 0 && !outstanding(hw) && mail_free(hw, k) && mail(hw, k, MAIL_JOB) != generation {⏎ ¦     if code != 0 && !outstanding(hw) && mail(hw, k, MAIL_JOB) != generation {⏎
# Outside the proofs: shared words. A mailbox is taken twice in one job (compiled: `but none of the mailboxes that it had`).
~rv_vm ¦ c3-adopt-own-again ¦     if code != 0 && !outstanding(hw) && mail_free(hw, k) && mail(hw, k, MAIL_JOB) != generation {⏎ ¦     if code != 0 && !outstanding(hw) && mail_free(hw, k) {⏎
# Outside the proofs: shared words. Places on processors of another kind are kept (compiled: `places on another kind are none`).
~rv_vm ¦ c3-kinds-mixed ¦         if hw_word_get(hw, CPU_KIND + best) == kind {⏎ ¦         if hw_word_get(hw, CPU_KIND + best) != 0 {⏎
# Outside the proofs: shared words. A machine that is noted as parked is not scrubbed as it is stopped (compiled: `the place is scrubbed`).
~rv_vm ¦ c3-aside-not-forgotten ¦         if aside && code != 0 && mail( ¦         if !aside && code != 0 && mail(
# A processor says that a record is in though no VMCS could be built of it.
rv_vm ¦ c3-import-unbuilt ¦             if !builds(hw, saved, config, layout, hw_vm_at(hw, vm), hw_vm_long(hw, vm), slot) {⏎ ¦             if !builds(hw, saved, config, layout, hw_vm_at(hw, vm), hw_vm_long(hw, vm), slot) && job == 0 {⏎
# Outside the proofs, as what a guest is told is in shared words; vm-clone.py --part private sees each of these. The clone is not told who it is.
~rv_shell ¦ c3-clone-untold ¦     put_place(hw, &wires.graph, vms, disks, to, owner);⏎    let now = hw_tsc(hw); ¦     put_place(hw, &wires.graph, vms, disks, task.source % 64, owner);⏎    let now = hw_tsc(hw);
# Outside the proofs: shared words. The clone's card is told to be the other machine's (vm-clone.py --part private).
~rv_shell ¦ c3-clone-parents-card ¦     let now = hw_tsc(hw);⏎    hw_word_put(hw, owner_at(to, OWNER_GUEST), ¦     hw_word_put(hw, owner_at(to, OWNER_MAC), wires.graph.ports[(task.source % 64) as usize].mac);⏎    let now = hw_tsc(hw);⏎    hw_word_put(hw, owner_at(to, OWNER_GUEST),
# Outside the proofs: shared words. The place has the generation of the machine that it had before, not the one that the gate is for (vm-clone.py).
~rv_shell ¦ c3-clone-old-generation ¦     put_place(hw, &wires.graph, vms, disks, to, owner);⏎    let now = hw_tsc(hw); ¦     put_place(hw, &wires.graph, vms, disks, to, vms.owner[to as usize]);⏎    let now = hw_tsc(hw);
# The clone gets the question that the other machine had already (`fork_open`, `asked`).
rv_shell ¦ c3-clone-old-question ¦     task.asked = next_challenge(task.asked, now);⏎    identity_ask(hw, to, 3, task.asked); ¦     let _ = next_challenge(task.asked, now);⏎    identity_ask(hw, to, 3, task.asked);
# The clone is to go on though its last processor's record was not handed over: `fork_fill` says that each was given one. vm-clone.py sees it only by its time limit: the job
# waits for that processor for good, and no text says so.
rv_vm ¦ c3-fill-one-less ¦     if fork.at <= fork.count && fork.at <= 64 {⏎ ¦     if fork.at < fork.count && fork.at <= 64 {⏎
# The first frame after a driver's reset is lost: that a ring begins anew is only found when the frame was to go into it, as it is another machine's ring that is looked at first
# (compiled, too: `the first frame after a driver's reset`).
rv_vm ¦ c3-first-frame-lost ¦     settle_ring(hw, turns, vm, NET);⏎    give_now( ¦     settle_ring(hw, turns, vm ^ 1, NET);⏎    give_now(

# ---- rv_state, D3: the header's root and rate, the profile's end, and who the machine is (docs/STATE.md)

# A machine without a disk could be written with a root's sectors too.
rv_state ¦ d3-no-root-with-sectors ¦     if root == NO_ROOT { sectors == 0 } else { ¦     if root == NO_ROOT { true } else {
# A root in the very volume of the state.
rv_state ¦ d3-root-is-state ¦ root < NO_ROOT && root != state && ¦ root < NO_ROOT &&
# A root of no sectors, which is a second way to say that there is none.
rv_state ¦ d3-root-of-nothing ¦  && sectors != 0 && sectors <= ROOT_SECTORS ¦  && sectors <= ROOT_SECTORS
# The stub's rate with a ratio that nobody measured.
rv_state ¦ d3-stub-ratio-kept ¦         return ratio == 0 && crystal == 0; ¦         return crystal == 0;
# The processor's rate is not compared with its ratio and crystal.
rv_state ¦ d3-cpuid-rate-any ¦     khz == crystal * times / by / 1000 ¦     khz <= crystal * times / by / 1000
# A leaf behind the last one that is listed.
rv_state ¦ d3-profile-tail ¦         if p[n] != 0 {⏎            return false;⏎        }⏎        n += 1; ¦         if p[n] != 0 && n < 510 {⏎            return false;⏎        }⏎        n += 1;
# A trunk with one VLAN twice.
rv_state ¦ d3-tag-twice ¦             if tag != 0 && w[2 + j] == tag { ¦             if tag == 0 && w[2 + j] == tag {
# VLAN 4095.
rv_state ¦ d3-tag-4095 ¦ (tag == 0 || tag > 4094) ¦ (tag == 0 || tag > 4095)
# A private machine with the addresses of another place.
rv_state ¦ d3-plan-other-place ¦ router == 0x0ad5_0001 + slot * 256 && ¦ router % 256 == 1 &&
# A segment's address that is another machine's.
rv_state ¦ d3-plan-other-address ¦ own == router + 1 + slot && ¦ own / 256 == router / 256 &&
# A trunk in a segment that has a gateway.
rv_state ¦ d3-plan-trunk ¦     how == 2 && w[WHO_MODE] == 2 && ¦     how == 2 && w[WHO_MODE] >= 2 &&
# The name is not compared with the header's: the devices of another image are taken.
rv_state ¦ d3-who-other-name ¦  || w[WHO_NAME] != h[HEAD_SOURCE] ||  ¦  || w[WHO_NAME] == h[HEAD_NAME] ||
# An address of a group of cards.
rv_state ¦ d3-who-group ¦ w[WHO_MAC] % 4 != 2 ¦ w[WHO_MAC] % 4 < 2
# Something behind the last word that says anything.
rv_state ¦ d3-who-tail ¦         if w[i] != 0 {⏎            return false;⏎        }⏎        i += 1;⏎    }⏎    true ¦         if w[i] != 0 && i < 511 {⏎            return false;⏎        }⏎        i += 1;⏎    }⏎    true
# Where the machine goes on the switch is not compared: one that was made again with the same name is taken.
rv_state ¦ d3-stays-other-switch ¦     while i < 11 {⏎        if was[i] != here[i] { ¦     while i < 11 {⏎        if i < 10 && was[i] != here[i] {
# A gateway that is there now and was not, or the other way round.
rv_state ¦ d3-stays-other-way ¦     if was[WHO_HOW] != here[WHO_HOW] || was ¦     if was
# Another gateway's address.
rv_state ¦ d3-stays-other-router ¦ was[WHO_MODE] != 0 && was[WHO_ROUTER] != here[WHO_ROUTER] ¦ was[WHO_MODE] > 2 && was[WHO_ROUTER] != here[WHO_ROUTER]
# The same machine with another card than its guest has read.
rv_state ¦ d3-stays-other-card ¦     !same || was[WHO_MAC] == here[WHO_MAC] && ¦     !same ||
# Another machine as the same one.
rv_state ¦ d3-stays-other-id ¦  && was[WHO_ID] == here[WHO_ID]⏎ ¦ ⏎
# The checksum leaves out one byte of eight.
rv_state ¦ d3-crc-seven ¦     let mut left: u64 = 8;⏎    while left > 0 {⏎        c = c / 256 ^ table ¦     let mut left: u64 = 7;⏎    while left > 0 {⏎        c = c / 256 ^ table
# The checksum's table has other bytes' entries.
rv_state ¦ d3-crc-other-table ¦ = crc_byte(i); ¦ = crc_byte(i ^ 128);
# A byte is looked up and not taken out.
rv_state ¦ d3-crc-no-shift ¦ c = c / 256 ^ table ¦ c = c ^ table

# ---- rv_volumes, D3: images, and what a saved machine changes in the inventory (docs/INVENTORY.md)

# An image whose state is not ready counts.
rv_volumes ¦ d3-image-not-ready ¦ bank[row + 16] != 1 || bank[row + 14] != 1 ¦ bank[row + 14] != 1
# The state's size is not what the memory needs.
rv_volumes ¦ d3-image-any-size ¦  || bank[row + 10] != state_sectors(size) { ¦  {
# An image of a disk without a root counts.
rv_volumes ¦ d3-image-no-root ¦ if bare != (bank[row + 11] == 0) || bare != (bank[row + 9] == 0) { ¦ if bare != (bank[row + 11] == 0) {
# What the machine that an image seals says is not looked at.
rv_volumes ¦ d3-image-any-owner ¦ its != NOWHERE && owner_good(bank, its, at) ¦ its != NOWHERE
# Images are not looked at at all.
rv_volumes ¦ d3-images-unread ¦  && images_good(bank) && once ¦  && once
# A suspended machine may be on another disk than its image was made of.
rv_volumes ¦ d3-owner-other-disk ¦  && bank[row + 9] == bank[its + 9] && bank[row + 10] ¦  && bank[row + 10]
# A machine for branches only may have an image without a root.
rv_volumes ¦ d3-owner-branch-no-root ¦ bank[row + 8] == 0 && bank[its + 8] != 128 ¦ bank[row + 8] == 0
# A machine that is suspended already is saved once more.
rv_volumes ¦ d3-save-suspended ¦     if its[6] != 0 {⏎        return Change::Sealed;⏎    }⏎    if its[8] == 1 { ¦     if its[8] == 1 {
# A machine on a partition is saved, whose disk nobody copies.
rv_volumes ¦ d3-save-partition ¦     if its[8] == 1 {⏎        return Change::Partition;⏎    }⏎ ¦
# The state may go to a volume that something refers to.
rv_volumes ¦ d3-save-state-used ¦  || id == 0xffff_ffff_ffff_ffff || !unnamed(bank, state) { ¦  || id == 0xffff_ffff_ffff_ffff || state >= VOLUMES {
# The root may be the state's volume.
rv_volumes ¦ d3-save-root-is-state ¦ (root == state || !unnamed(bank, root)) ¦ !unnamed(bank, root)
# The save ends with the machine's row not saying that it is suspended: READY without a seal.
rv_volumes ¦ d3-saved-not-sealed ¦     its[6] = 1;⏎    its[7] = head[20];⏎ ¦     its[7] = head[20];⏎
# The image does not say which machine it seals.
rv_volumes ¦ d3-saved-no-owner ¦     row[17] = its[0];⏎    its[6] = 1; ¦     its[6] = 1;
# **Wrong root**: the image's root is the state's volume's neighbour, the machine's own disk not cloned.
rv_volumes ¦ d3-saved-wrong-root ¦ row[8] = if with { head[32] - 1 } else { VOLUMES }; ¦ row[8] = if with { head[24] - 1 } else { VOLUMES };
# The operation stays pending when the image is ready: two publications, with a cut between.
rv_volumes ¦ d3-saved-pending ¦     quiet(&mut head);⏎    put_row(bank, 0, &head);⏎    put_row(bank, m, &its); ¦     put_row(bank, 0, &head);⏎    put_row(bank, m, &its);
# The header's CRC is not the one that was written.
rv_volumes ¦ d3-saved-no-crc ¦     row[15] = sum;⏎ ¦
# Another machine than the pending BUILD's is sealed.
rv_volumes ¦ d3-saved-other-machine ¦     if its[0] == 0 || its[0] != head[15] || ¦     if its[0] == 0 ||
# **A consumed image entered again**: a machine that is not suspended goes on from an image.
rv_volumes ¦ d3-consume-twice ¦     if bank[(m + 6) as usize] != 1 {⏎        return Change::Sealed;⏎    }⏎    let at = image_of(bank, bank[(m + 7) as usize]); ¦     let at = image_of(bank, bank[(m + 7) as usize]);
# A machine goes on from an image that seals another.
rv_volumes ¦ d3-consume-other ¦  || bank[(at + 17) as usize] != bank[m as usize] { ¦  {
# The image's row stays after its volumes are given up.
rv_volumes ¦ d3-consume-row-stays ¦     put_row(bank, at, &nothing);⏎ ¦
# The machine stays sealed though its image is gone.
rv_volumes ¦ d3-consume-stays-sealed ¦         bank[(m + 6) as usize] = 0;⏎        bank[(m + 7) as usize] = 0;⏎ ¦         bank[(m + 7) as usize] = 0;⏎
# The image's root is not removed with it.
rv_volumes ¦ d3-consume-root-stays ¦         aim(&mut head, 1, row[8], 3, row[11], row[0], row[7]);⏎    }⏎    let nothing ¦     }⏎    let nothing
# **Discard of the only image of a machine for branches.**
rv_volumes ¦ d3-discard-branch-only ¦     if bank[(m + 6) as usize] != 1 {⏎        return Change::Sealed;⏎    }⏎    let_image_go(bank, at, m, job)⏎}⏎⏎/// Has the draft say that a branch ¦     let_image_go(bank, at, m, job)⏎}⏎⏎/// Has the draft say that a branch
# A branch may be made in a volume that something refers to.
rv_volumes ¦ d3-restore-used ¦  || first >= 0xffff_ffff_ffff_fffe || !unnamed(bank, vol) { ¦  || first >= 0xffff_ffff_ffff_fffe || !unnamed(bank, vol) && vol >= VOLUMES {
# A restore goes over a machine that the image does not seal.
rv_volumes ¦ d3-restore-over-other ¦     if its != 0 && !own {⏎        return Change::Sealed;⏎    }⏎ ¦
# The machine that was restored is suspended still.
rv_volumes ¦ d3-restored-sealed ¦     new[6] = 0;⏎    new[7] = 0;⏎ ¦     new[7] = 0;⏎
# The image seals the machine still that a restore put on another disk.
rv_volumes ¦ d3-restored-image-seals ¦         bank[(at + 17) as usize] = 0;⏎    } else { ¦     } else {
# The branch's row names the volume after it.
rv_volumes ¦ d3-restored-wrong-volume ¦ bank[(bound + 1) as usize] = head[24] - 1; ¦ bank[(bound + 1) as usize] = head[24] % 128;
# The sealed disk of an ordinary machine goes this way.
rv_volumes ¦ d3-drop-not-suspended ¦     if its[6] != 1 {⏎        return Change::Sealed;⏎    }⏎    let at = image_of(bank, its[7]); ¦     let at = image_of(bank, its[7]);
# A machine without its disk could still go on from its image: what was read may be on a root that is gone.
rv_volumes ¦ d3-drop-still-suspended ¦     its[6] = 2;⏎ ¦
# The disk of a machine goes though its image has no copy.
rv_volumes ¦ d3-drop-no-copy ¦  || bank[(at + 8) as usize] >= VOLUMES || bank[(bound + 1) as usize] >= VOLUMES { ¦  || bank[(bound + 1) as usize] >= VOLUMES {
# The disk is to be removed, and its row stays.
rv_volumes ¦ d3-drop-row-stays ¦     unbind(bank, bound);⏎    put_row ¦     put_row
# The image's own machine comes back with another row than it had: another port or other addresses.
rv_volumes ¦ d3-restored-other-row ¦     let mut new = if own { row_at(bank, m) } else { *row }; ¦     let mut new = if own { *row } else { *row };

# ---- rv_area, D3: the state of a saved machine, and its sealed disk (docs/INVENTORY.md, "Images")

# **A sealed disk reached by its machine**: the row's mode is not looked at.
rv_area ¦ d3-bound-sealed ¦     if bank[(64 + vm * 64 + 6) as usize] != 0 {⏎        return 0;⏎    }⏎    tied(bank, vm) ¦     tied(bank, vm)
# The state is written over a target that is no state: a branch, which has a name.
rv_area ¦ d3-put-any-target ¦     if volumes.work.graph[25] != 2 {⏎        return VOLUMES;⏎    }⏎ ¦
# The state is written after its operation is over, or while it is removed.
rv_area ¦ d3-put-while-cleaned ¦     target(volumes, 0, BUILD)⏎ ¦     target(volumes, 0, CLEAN)⏎
# The header's sectors are written with the rest: a state that is cut off has a header.
rv_area ¦ d3-put-header ¦  || sector < STATE_HEADER || sector >= all ¦  || sector >= all
# **A short window**: the last sector of it is not written, and all is said to be well.
rv_area ¦ d3-put-short ¦     let did = store_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count);⏎    give_back(&mut disks.volumes);⏎    did⏎}⏎⏎/// Writes the first `count` sectors of `work.words` to the state ¦     let did = store_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, if count > 1 { count - 1 } else { count });⏎    give_back(&mut disks.volumes);⏎    did⏎}⏎⏎/// Writes the first `count` sectors of `work.words` to the state
# The header is written before the drive keeps the rest.
rv_area ¦ d3-header-before-rest ¦     if !matches!(sync_next(disks, hw), Outcome::Done) || !put_header(disks, hw, vol) || ¦     if !put_header(disks, hw, vol) ||
# **READY is published before the header's flush.**
rv_area ¦ d3-ready-before-flush ¦  || !put_header(disks, hw, vol) || !matches!(sync_next(disks, hw), Outcome::Done) { ¦  || !put_header(disks, hw, vol) {
# The row gets the CRC of the header's first half.
rv_area ¦ d3-header-half-crc ¦     crc(&words[..512])⏎ ¦     crc(&words[..256])⏎
# Three of a window's four parts are moved, and all four are counted.
rv_shell ¦ d3-window-short ¦     while n < 4 { ¦     while n < 3 {
# Every window of the memory goes to the place of the first, and is counted as saved.
rv_shell ¦ d3-window-same-place ¦ !put_state(disks, hw, AT_MEMORY + done / 512, WINDOW) ¦ !put_state(disks, hw, AT_MEMORY, WINDOW)
# The memory is read while the machine may still write it.
rv_shell ¦ d3-window-running ¦  || !parked(hw, vm, task.fork.job) {⏎            return WAITS; ¦  {⏎            return WAITS;
# What is read as the memory is another place of the state.
rv_shell ¦ d3-window-elsewhere ¦         if !get_state(disks, hw, id, AT_MEMORY + done / 512, WINDOW) { ¦         if !get_state(disks, hw, id, AT_MEMORY + done / 1024, WINDOW) {
# The machine is stopped, and its memory cleared, before the drive has the image.
rv_shell ¦ d3-retired-early ¦     if phase == 7 {⏎        return save_retire( ¦     if phase == 5 {⏎        return save_retire(
# A machine from an image goes on before the inventory says so.
rv_shell ¦ d3-entered-early ¦     if phase == 9 {⏎        return load_go( ¦     if phase == 5 {⏎        return load_go(
# **A machine goes on, and its image is not used up**: it could be entered again, on a disk that went on.
rv_shell ¦ d3-consumed-unsaid ¦ JOB_RESUME);⏎        return if matches!(change, Change::Made) { publish_loaded(hw, trial, task, disks) } ¦ JOB_RESUME);⏎        return if matches!(change, Change::Made) { WENT }
# A state's header is changed behind its check.
rv_shell ¦ d3-header-after-check ¦     if !head_check(h) {⏎        return NOT_MADE;⏎    }⏎ ¦     if !head_check(h) {⏎        return NOT_MADE;⏎    }⏎    h[HEAD_MIB] = 0;⏎
# A volume of an image is reached by its number.
rv_shell ¦ d3-hidden-by-number ¦     if is_hidden(&disks.volumes.work.graph, vol) {⏎        return if classify_word( ¦     if vol >= VOLUMES {⏎        return if classify_word(
# The memory's checksum is not looked at.
rv_shell ¦ d3-memory-unchecked ¦         if crc_end(task.image.crc) != task.image.crcs[3] { ¦         if crc_end(task.image.crc) != crc_end(task.image.crc) {
# The profile is compared with the checksum of another part.
rv_shell ¦ d3-profile-other-sum ¦ crc_end(crc_more(CRC_START, was)) != task.image.crcs[0] ¦ crc_end(crc_more(CRC_START, was)) != task.image.crcs[2]
# The processors' records are given to them before their checksum is looked at.
rv_shell ¦ d3-records-early ¦             if crc_end(task.image.crc) != task.image.crcs[1] {⏎                return BAD_STATE; ¦             if crc_end(task.image.crc) == 0 {⏎                return BAD_STATE;
# The records that the processors got were read anew, and nobody looks whether they are those that had the checksum.
rv_shell ¦ d3-records-unchecked ¦     if crc_end(task.image.crc) != task.image.crcs[1] {⏎        return BAD_STATE;⏎    }⏎ ¦
# The devices that the machine gets were read anew, and of who it is and how it is plugged in nobody looks whether it is what had the checksum.
rv_shell ¦ d3-devices-who-unchecked ¦     if crc_more(CRC_START, &disks.volumes.work.words[..4736]) != task.image.part { ¦     if crc_more(CRC_START, &disks.volumes.work.words[..4224]) != task.image.part {
# The whole devices' part is held against the memory's checksum.
rv_shell ¦ d3-devices-any-sum ¦ else if end == AT_MEMORY { 2 } else { 3 }; ¦ else if end == AT_MEMORY { 3 } else { 3 };
# Outside the proofs: a machine goes on in its own place though its network is another one. What is compared is `Stays`, which is proved. It is a second check: nothing that a
# suspended machine is plugged into can be changed or taken away (`vm-suspend.py --part limits` tries it all), so only an inventory that was changed offline would be seen by it.
~rv_shell ¦ d3-net-unasked ¦         if !who_stays(was, here, true) { ¦         if false && !who_stays(was, here, true) {
# **A suspended machine's disk is written.**
rv_shell ¦ d3-write-sealed ¦     let vm = whose(&disks.of, vol);⏎    // A suspended machine has its disk no more as far as `of` goes, and what is on it is to be what the image was made with.⏎    if is_sealed(disks, vol) { ¦     let vm = whose(&disks.of, vol);⏎    if vol >= VOLUMES {
# A machine whose power was cut goes on from where it was held.
rv_shell ¦ d3-thaw-cut ¦         if vms.state[vm as usize] == RUNNING {⏎            let went = fork_back ¦         if vms.state[vm as usize] != ABSENT {⏎            let went = fork_back
# The image is read before there is memory for it.
rv_shell ¦ d3-place-late ¦     } else if step == 4 {⏎        load_place( ¦     } else if step == 5 {⏎        load_place(
# The end of a save says that it was done though the drive did not take the publication.
rv_area ¦ d3-ready-unsaid ¦     if publish_kept(disks, hw) { Change::Made } else { Change::Drive } ¦     if publish_kept(disks, hw) { Change::Made } else { Change::Made }
# What is read is the image's root, not its state.
rv_area ¦ d3-get-root ¦     let vol = disks.volumes.work.graph[(at + 7) as usize];⏎    let all = disks.volumes.work.graph[(at + 10) as usize]; ¦     let vol = disks.volumes.work.graph[(at + 8) as usize];⏎    let all = disks.volumes.work.graph[(at + 10) as usize];
# What was read is said to be there though the drive failed.
rv_area ¦ d3-get-unsaid ¦     did && disks.volumes.mounted⏎ ¦     did || disks.volumes.mounted⏎
# **The header's CRC is not checked.**
rv_area ¦ d3-header-unchecked ¦     header_sum(words) == sum⏎ ¦     header_sum(words) != 0⏎
# The second number may be the first.
rv_area ¦ d3-numbers-same ¦     *other = VOLUMES;⏎    if two ¦     *other = vol;⏎    if two
# A number that a volume has is taken for one that is free.
rv_area ¦ d3-number-taken ¦         if sectors != NO_VOLUME {⏎            vol += 1; ¦         if sectors == NO_VOLUME {⏎            vol += 1;
# Another machine's sealed disk is said to be nobody's.
rv_area ¦ d3-sealed-by-last ¦     while slot < 64 {⏎        if vol < VOLUMES && bank ¦     while slot < 63 {⏎        if vol < VOLUMES && bank
# An ordinary machine's disk is said to be sealed.
rv_area ¦ d3-sealed-by-any ¦         if vol < VOLUMES && bank[(64 + slot * 64 + 6) as usize] != 0 && tied ¦         if vol < VOLUMES && tied
# The state's chunks are counted without the 1 MiB before the memory.
rv_area ¦ d3-chunks-short ¦     4 + mib * 4⏎ ¦     mib * 4⏎
# Outside the proofs: a save begins without room for its state. It is a second check behind the one that the shell does before there is a job (`w3f-save-room`), so with that one
# in place nothing sees it: between the two no other command is taken.
~rv_area ¦ d3-save-no-room ¦     if free_chunks(&disks.volumes) < state_chunks(mib) {⏎        return Change::Room;⏎    }⏎ ¦
# Outside the proofs: a machine that is sealed finds the partition for its number (what is bare is not claimed). It is a second check: a machine that is saved has a volume or no
# disk, never a partition (`save_first`), and one that is sealed is not started by anything that would look, so nothing sees it.
~rv_area ¦ d3-sealed-partition ¦  || disks.volumes.work.graph[at + 6] != 0); ¦ );

# ---- W3's reviews: what was not proved, and what is now

# The frame of a private machine is judged by the card of the next one (`Passed`: the card is the graph's for this machine).
rv_net ¦ review-private ¦ passes(ways, vm, ways.cards[vm as usize], &f) ¦ passes(ways, vm, ways.cards[((vm + 1) % 64) as usize], &f)
# The card that the ways have for a machine is the next one's.
rv_net ¦ w3f-cards-next ¦ own_card(&wires.graph, vm); ¦ own_card(&wires.graph, (vm + 1) % 64);
# A driver's reset does not end what was another machine's to send: the first frames of the new ring are lost.
rv_vm ¦ w3f-drop-stays ¦     if came != 0 {⏎        turns.drop[i as usize] = 0;⏎ ¦     if came != 0 {⏎
# The count of frames that are another machine's never gets less: a clone sends nothing, ever.
rv_vm ¦ w3f-drop-never-less ¦     turns.drop[i as usize] = left - 1;⏎ ¦     turns.drop[i as usize] = left;⏎
# **A frame that was the other machine's to send leaves by the copy**: it is asked of another machine's ring whose it is.
rv_vm ¦ w3f-inherited-sent ¦     if not_its_own(turns, vm) || len <= FRAME { 0 } ¦     if not_its_own(turns, (vm + 1) % 64) || len <= FRAME { 0 }
# The last of them is said to be the copy's own.
rv_vm ¦ w3f-inherited-last ¦     let left = turns.drop[i as usize];⏎    if left == 0 { ¦     let left = turns.drop[i as usize];⏎    if left <= 1 {
# One frame less is counted than there are.
rv_vm ¦ w3f-inherited-less ¦ (there + 0x1_0000 - turns.seen[i as usize] % 0x1_0000) % 0x1_0000; ¦ (there + 0xffff - turns.seen[i as usize] % 0x1_0000) % 0x1_0000;
# The ring that a copy has is not looked at, and one that it has not is.
rv_vm ¦ w3f-inherited-unasked ¦     if rings == 0 {⏎        return;⏎    }⏎    let there = ¦     if rings != 0 {⏎        return;⏎    }⏎    let there =
# It is the other machine's ring that is looked at.
rv_vm ¦ w3f-inherited-other ¦         send_from_here(hw, layout, turns, fork.to);⏎ ¦         send_from_here(hw, layout, turns, fork.from);⏎
# An answer to an earlier question is taken.
rv_vm ¦ w3f-said-any-question ¦     if said.vm == vm && said.challenge == challenge { ¦     if said.vm == vm {
# Another machine's answer is taken.
rv_vm ¦ w3f-said-any-machine ¦     if said.vm == vm && said.challenge == challenge { ¦     if said.challenge == challenge {
# **The clone is told as up without any word of its guest.**
rv_shell ¦ review-done ¦     said_to(said, to, asked) == SAID_DONE && rv_net::settle(hw, wires, to) ¦     rv_net::settle(hw, wires, to)
# **That the drive did not take a publication is not noted**: a suspend goes on to stop its machine, and no image has it.
rv_shell ¦ review-why-unsaid ¦     shell.task.why = went;⏎    if at == PUBLISH ¦     if at == PUBLISH
# A resume whose publication was refused lets the machine go on, as one that is suspended still.
rv_shell ¦ review-load-why ¦     if phase == UNDOING || phase > PUBLISH && task.why != 0 {⏎        return load_undo ¦     if phase == UNDOING {⏎        return load_undo
# A suspend whose publication was refused stops the machine.
rv_shell ¦ review-save-why ¦     if phase == UNDOING || phase > PUBLISH && task.why != 0 {⏎        return save_undo ¦     if phase == UNDOING {⏎        return save_undo
# A copy that the inventory did not take is filled and let go.
rv_shell ¦ review-fork-why ¦     if phase == UNDOING || phase > PUBLISH && task.why != 0 {⏎        return fork_undo ¦     if phase == UNDOING {⏎        return fork_undo
# The undo of a save stops the machine in the next place, which has nothing to do with the job.
rv_shell ¦ review-undo-next ¦             task.fork.at = 1;⏎        }⏎        let vm = task.plan.slot % 64; ¦             task.fork.at = 0;⏎        }⏎        let vm = task.plan.slot % 64;
# **A step of a resume says that it published, and did not.**
rv_shell ¦ review-skip-phase ¦         load_step(hw, config, layout, trial, vms, wires, job, task, disks, turns, forgotten, phase)⏎    }⏎ ¦         load_step(hw, config, layout, trial, vms, wires, job, task, disks, turns, forgotten, if phase == PUBLISH { 8 } else { phase })⏎    }⏎
# The same of a suspend.
rv_shell ¦ w3f-skip-save ¦     if phase == PUBLISH {⏎        return save_end(hw, vms, task, disks);⏎    }⏎ ¦     if phase == PUBLISH {⏎        return WENT;⏎    }⏎
# The machine is stopped though the drive does not have it as suspended by this image.
rv_shell ¦ w3f-retire-unasked ¦     if !is_suspended(&disks.volumes.work.graph, vm, task.image.id) {⏎        return NOT_TAKEN; ¦     if task.image.id == 0 {⏎        return NOT_TAKEN;
# Any image is good enough for that.
rv_shell ¦ w3f-retire-any-image ¦     id != 0 && bank[at + 6] == 1 && bank[at + 7] == id⏎ ¦     id != 0 && bank[at + 6] == 1 && bank[at + 7] != 0⏎
# The machine goes on though the drive has it as suspended.
rv_shell ¦ w3f-enter-unasked ¦         if !is_loaded(&disks.volumes.work.graph, task) {⏎            return NOT_TAKEN; ¦         if task.plan.slot >= 64 {⏎            return NOT_TAKEN;
# The copy goes on in a place that the inventory has another machine in.
rv_shell ¦ w3f-enter-any-row ¦         if disks.volumes.work.graph[64 + to * 64] != task.plan.machine { ¦         if disks.volumes.work.graph[64 + to * 64] == 0 {
# The checksum of the memory in the header is another one than that of what was written.
rv_shell ¦ review-crc ¦     task.image.crcs[3] = crc_end(task.image.crc); ¦     task.image.crcs[3] = crc_end(task.image.crc) ^ 1;
# **The disk of a suspended machine goes though its image was not read.**
rv_shell ¦ w3f-drop-unread ¦     if !whole && (task.image.at == 0 || task.image.at < state_end(task.image.mib)) {⏎        return NOT_TAKEN;⏎    }⏎ ¦
# It goes when only the header was read.
rv_shell ¦ w3f-drop-header-only ¦     if !whole && (task.image.at == 0 || task.image.at < state_end(task.image.mib)) { ¦     if !whole && task.image.at == 0 {
# A part whose checksum is wrong counts as read.
rv_shell ¦ w3f-read-any-sum ¦         if crc_end(sum) != task.image.crcs[which] { ¦         if crc_end(sum) == task.image.crcs[which] {
# The devices' part and the memory are held against each other's checksum.
rv_shell ¦ w3f-read-other-part ¦ else if end == AT_MEMORY { 2 } else { 3 }; ¦ else if end == AT_MEMORY { 3 } else { 2 };
# What is behind the devices' words is not looked at: a state that nobody could load.
rv_shell ¦ w3f-read-skips ¦     let next = at + count;⏎    task.image.at = next; ¦     let next = at + count + 1;⏎    task.image.at = next;
# The state is read from another row of the inventory than the image's.
rv_area ¦ w3f-other-row ¦     let vol = disks.volumes.work.graph[(at + 7) as usize];⏎    let all ¦     let vol = disks.volumes.work.graph[7303];⏎    let all
# **The job is over, and its machine still runs**: it is the copy's place that is said to have stopped.
rv_shell ¦ w3f-over-running ¦     mark(&mut shell.vms, vm as usize, STOPPED);⏎    put_text(hw, b"stopped, as if ¦     mark(&mut shell.vms, to, STOPPED);⏎    put_text(hw, b"stopped, as if
# The job is over though its drive is there, and nothing takes back what it made.
rv_shell ¦ w3f-over-mounted ¦     if disks.volumes.mounted {⏎        return;⏎    }⏎    put_text(hw, b"inventory and image ¦     if disks.volumes.mounted {⏎        end_job(&mut shell.job);⏎        return;⏎    }⏎    put_text(hw, b"inventory and image
# It is over though its copy runs.
rv_shell ¦ w3f-over-copy-runs ¦     if shell.job.kind == JOB_FORK && shell.vms.state[to] == RUNNING {⏎        return;⏎    }⏎ ¦
# `vm stop web junk` stops it.
rv_shell ¦ w3f-stop-more-typed ¦     word_start(&shell.typed.bytes, len, end) == len && vm < 64 ¦     vm < 64
# The stop is for the machine after the one that is named.
rv_shell ¦ w3f-stop-next ¦ vm < 64 && vm + 1 == whose && shell ¦ vm < 64 && vm == whose && shell
# `stor recover now` has the drive looked for.
rv_shell ¦ w3f-recover-more-typed ¦  == CMD_STOR_RECOVER && start == shell.typed.len⏎ ¦  == CMD_STOR_RECOVER && start <= shell.typed.len⏎
# A machine runs that the inventory has as suspended, and nobody minds: it is another word of its row that is looked at.
rv_shell ¦ w3f-runs-suspended ¦         } else if !same_row(bank, vms, slot) || bank[at + 6] != 0 && vms.state[slot] == RUNNING { ¦         } else if !same_row(bank, vms, slot) || bank[at + 8] != 0 && vms.state[slot] == RUNNING {
# **A way in is copied with the machine.**
rv_shell ¦ w3f-copy-forward ¦  != bank[(76 + from * 64) as usize + i] || bank[5697 + i * 8] == id { ¦  != bank[(76 + from * 64) as usize + i] {
# The clone's port is not looked at.
rv_shell ¦ w3f-copy-port ¦         if i < 11 && bank[(76 + to * 64) as usize + i] != bank[(76 + from * 64) as usize + i] || bank ¦         if bank
# One of the port's words is not.
rv_shell ¦ w3f-copy-port-last ¦         if i < 11 && bank[(76 + to ¦         if i < 10 && bank[(76 + to
# Tab adds the whole name of the first image, though others begin the same.
rv_shell ¦ w3f-tab-first-image ¦                 lcp = shared_prefix(&first, &c, lcp);⏎            }⏎            matches += 1;⏎        }⏎        idx += 1;⏎    }⏎    if matches == 0 {⏎        return 0; ¦                 lcp = first.len;⏎            }⏎            matches += 1;⏎        }⏎        idx += 1;⏎    }⏎    if matches == 0 {⏎        return 0;
# A blank follows a name that is not whole.
rv_shell ¦ w3f-tab-blank ¦         typed.len += 1;⏎        return 2;⏎    }⏎    1⏎ ¦         typed.len += 1;⏎        return 2;⏎    }⏎    if typed.len < LINE {⏎        typed.bytes[typed.len] = 32;⏎        typed.len += 1;⏎    }⏎    1⏎
# The last image's name is not known.
rv_shell ¦ w3f-tab-last-image ¦     while idx < IMAGES {⏎        let c = image_cand ¦     while idx < IMAGES - 1 {⏎        let c = image_cand
# Names of machines are offered for an image.
rv_shell ¦ w3f-tab-not-images ¦     if at > LINE {⏎        complete(hw, vms, typed); ¦     if at <= LINE {⏎        complete(hw, vms, typed);
# Equivalent: `LIVE_SAVE` is true. In a build where it is false, `vm suspend` begins a job that the build is not to do, and the proof refuses that.
~rv_shell ¦ w3f-begins-off ¦     if !LIVE_SAVE {⏎ ¦     if false {⏎
# A job begins with a part of its image counted as read or written already.
rv_shell ¦ ls-image-begun ¦     image.id = row[0];⏎    image.lo = row[1]; ¦     image.id = row[0];⏎    image.at = row[12];⏎    image.lo = row[1];
# **A machine is started again though there is a job.**
rv_shell ¦ again-in-a-job ¦     if !shell.begun || shell.job.kind != 0 {⏎        return;⏎    }⏎    let slot = asks_again( ¦     if !shell.begun {⏎        return;⏎    }⏎    let slot = asks_again(
# One that does not run is taken for one that asks.
rv_shell ¦ again-stopped ¦         if vms.state[i] == RUNNING && ended(hw, i as u64) && why(hw, i as u64) == WHY_AGAIN { ¦         if ended(hw, i as u64) && why(hw, i as u64) == WHY_AGAIN {
# It is started again though a processor still has it.
rv_shell ¦ again-not-down ¦     if !rv_vm::stop(hw, slot as u64) {⏎        return false;⏎    }⏎    mark( ¦     let _ = rv_vm::stop(hw, slot as u64);⏎    mark(
# The next machine is started in its place.
rv_shell ¦ again-next ¦ disks, slot as u64, forgotten) && shown { ¦ disks, slot as u64 + 1, forgotten) && shown {
# Outside the proofs: one that crashed is started again, too (test-regress.sh and `vm-reboot.py --part fault` see it).
~rv_shell ¦ again-after-crash ¦ && why(hw, i as u64) == WHY_AGAIN { ¦ && why(hw, i as u64) >= WHY_RESET {
# Outside the proofs: one that is to wait is said to be stopped, and is, and what it asked is forgotten (test-regress.sh and `vm-reboot.py --part many` see it).
~rv_shell ¦ again-not-waited ¦  && reason != WHY_AGAIN { ¦  {
# So does every job, as an image that is none yet has that.
rv_shell ¦ ls-no-image-begun ¦ part: 0, at: 0, time: 0, khz: 0, ¦ part: 0, at: 1, time: 0, khz: 0,
# Equivalent: `LIVE_FORK` is true. In a build where it is false, one without clones of machines that run begins one, and the proof refuses that.
~rv_shell ¦ w3f-clones-off ¦             let forks = LIVE_FORK && start4 >= len && runs(&shell.vms, source); ¦             let forks = start4 >= len && runs(&shell.vms, source);
# Outside the proofs: a save is asked for without room for it, and only the job finds that out (`vm-suspend.py --part limits`).
~rv_shell ¦ w3f-save-room ¦     let need = state_chunks(row[2]);⏎ ¦     let need = state_chunks(row[2]) / 1024;⏎
# **An image's root is made from the volume after the machine's.**
rv_shell ¦ w3f-root-of-next ¦ if second { mark - 1 } else { VOLUMES }); ¦ if second { mark % 128 } else { VOLUMES });
# A clone's disk is made from the volume that the copy is to have.
rv_shell ¦ w3f-clone-of-target ¦             let went = fill_target(hw, disks, 0, plan.from); ¦             let went = fill_target(hw, disks, 0, plan.vol);
# A machine is started from another volume than the image's.
rv_shell ¦ w3f-branch-of-other ¦         return fill_target(hw, disks, 0, task.plan.from); ¦         return fill_target(hw, disks, 0, task.plan.vol);
# A clone of a volume is made from volume 0 whatever is asked for.
rv_area ¦ w3f-build-from-first ¦         branch_target(&mut disks.volumes, hw, &mut disks.slots, i, from) ¦         branch_target(&mut disks.volumes, hw, &mut disks.slots, i, from / VOLUMES)
# ---- The second review of wave 3 ----
# A machine that the drive still has as suspended counts as one that goes on, so a restore, also under another name, lets its machine go before that.
rv_shell ¦ w4-restore-unpublished ¦     if bank[at] == 0 || bank[at + 6] != 0 || bank[12] == 1 { ¦     if bank[at] == 0 || bank[at + 6] > 1 || bank[12] == 1 {
# Nor is it asked whether what it was to be made of is still being made.
rv_shell ¦ w4-restore-in-building ¦     if bank[at] == 0 || bank[at + 6] != 0 || bank[12] == 1 { ¦     if bank[at] == 0 || bank[at + 6] != 0 || bank[12] == 3 {
# Whatever disk the drive has for the machine is taken for the branch that was made for it.
rv_shell ¦ w4-restore-any-disk ¦ (task.plan.from >= VOLUMES || bank[at + 9] == task.plan.id) ¦ (task.plan.from >= VOLUMES || bank[at + 9] != 0)
# A resume counts as published though its image is still there.
rv_shell ¦ w4-resume-image-stays ¦ image_of(bank, task.image.id) >= 15488; ¦ image_of(bank, task.plan.id) >= 15488;
# Or with another disk than the machine had.
rv_shell ¦ w4-resume-any-disk ¦ bank[at + 9] == task.plan.id && image_of ¦ bank[at + 9] != 0 && image_of
# The entry is by whether the drive has the machine as suspended, which says nothing of whether that was published.
rv_shell ¦ w4-enter-unasked ¦         if !is_loaded(&disks.volumes.work.graph, task) {⏎            return NOT_TAKEN;⏎        }⏎        load_open( ¦         if disks.volumes.work.graph[64 + to * 64 + 6] != 0 {⏎            return NOT_TAKEN;⏎        }⏎        load_open(
# The devices' part is compared with the checksum of the processors: `Loads` says of which words the one is that was right.
rv_shell ¦ w4-devices-other-sum ¦ end == AT_MEMORY { 2 } else { 3 }; ¦ end == AT_MEMORY { 1 } else { 3 };
# The branch is made of another root than the one that the header names.
rv_shell ¦ w4-root-not-the-one-named ¦     if h[HEAD_ROOT] != task.plan.from { ¦     if h[HEAD_ROOT] > task.plan.from {
# The memory that is counted is not the one that the machine has.
rv_shell ¦ w4-size-not-the-one-named ¦     if job.all != vms.size[to].wrapping_mul(0x10_0000) { ¦     if job.all > vms.size[to].wrapping_mul(0x10_0000) {
# The ID that the machine's disk is to have is the one of the volume that it is made of.
rv_shell ¦ w4-id-of-the-source ¦             task.plan.id = disks.volumes.work.graph[27]; ¦             task.plan.id = disks.volumes.work.graph[17];
# A volume from 64 on is dropped with an image that nobody looked at.
rv_shell ¦ w4-drop-high-unread ¦     let whole = task.plan.vol >= VOLUMES;⏎    if phase == 4 { ¦     let whole = task.plan.vol >= 64;⏎    if phase == 4 {
# The copy comes to run while some of its processors have no record yet.
rv_shell ¦ w4-copy-let-go-early ¦     if went == FORK_DONE && phase == 9 && task.step != LET_GO { ¦     if went != FORK_WAITS && phase == 9 && task.step != LET_GO {
# What the copy's guest says is taken as the answer to another question than the one that it was asked.
rv_shell ¦ w4-clone-any-answer ¦         if comes_up(hw, wires, to as u64, &task.heard, task.asked) {⏎            return WENT;⏎        }⏎        return if ¦         if comes_up(hw, wires, to as u64, &task.heard, task.fork.job) {⏎            return WENT;⏎        }⏎        return if
# Stricter: an answer says whose it is, and only the copy's own counts, so with the other one's no clone is ever told as done.
~rv_shell ¦ w4-clone-other-answers ¦     if phase == 10 {⏎        task.heard = identity_said(hw, to as u64); ¦     if phase == 10 {⏎        task.heard = identity_said(hw, from as u64);
# The question is the one that the machine was asked before, whose answer the copy has in its memory.
rv_shell ¦ w4-clone-asked-again ¦     task.asked = next_challenge(task.asked, now);⏎    identity_ask(hw, to, 3, task.asked); ¦     task.asked = next_challenge(0, task.asked);⏎    identity_ask(hw, to, 3, task.asked);
# A power cut is refused only when the copy was stopped already, which then has no place for its processors, and is still what the job goes on with.
rv_shell ¦ w4-cut-copy-first ¦     if !drained(&disks.slots, vm) || copies && !drained(&disks.slots, to as u64) { ¦     if vm >= 64 || copies && !drained(&disks.slots, to as u64) {
# Outside the proofs: that the processors that have a copy's places let go of them, which is in shared words. That a machine which the table has as stopped runs nowhere is
# proved (`Linked`). The compiled test looks at those words after the copy's memory was cleared.
~rv_shell ¦ w4-cut-copy-runs ¦     let quiet = !copies || rv_vm::stop(hw, to as u64); ¦     let quiet = !copies || to < 64;
# A blocked resume is ended by the name of another machine.
rv_shell ¦ w4-cut-load-other ¦     let whose = if loads { shell.job.target } else { shell.job.source };⏎    word_start ¦     let whose = if loads { shell.job.source } else { shell.job.source };⏎    word_start
# Outside the proofs: that the memory of a machine whose power was cut while it was saved is given up. The compiled test asks whose it is.
~rv_shell ¦ w4-cut-memory-stays ¦     if shell.job.kind != JOB_FORK {⏎        // It may be in an image ¦     if shell.job.kind == JOB_FORK {⏎        // It may be in an image
# Outside the proofs: which of a machine's shared words the place of a ring is in, as those have no contract (docs/INTERFACES.md). The compiled test sees that frames of the ring that
# the machine gets by are counted for the one that it sends by.
~rv_vm ¦ w4-count-other-ring ¦     let rings = ring_at(hw, vm, size, SENT);⏎    if rings == 0 {⏎        return;⏎    }⏎    let there = hw_vm_ask16 ¦     let rings = ring_at(hw, vm, size, NET);⏎    if rings == 0 {⏎        return;⏎    }⏎    let there = hw_vm_ask16
# Outside the proofs, for the same reason: no ring is found, so nothing counts as the other machine's. The compiled test sees those frames leave.
~rv_vm ¦ w4-count-never ¦     let rings = ring_at(hw, vm, size, SENT);⏎    if rings == 0 {⏎        return;⏎    }⏎    let there = hw_vm_ask16 ¦     let rings = ring_at(hw, vm, 0, SENT);⏎    if rings == 0 {⏎        return;⏎    }⏎    let there = hw_vm_ask16
# The count of the machine that was in the place before stays, so the next one's first frames go nowhere.
rv_vm ¦ w4-count-stays ¦         turns.drop[ring] = 0;⏎        i += 1; ¦         i += 1;
# Whose frames they are is found out for another machine than the one that was restored.
rv_shell ¦ w4-restore-counts-next ¦         send_from_here(hw, layout, turns, vm);⏎    }⏎    set_cut ¦         send_from_here(hw, layout, turns, (vm + 1) % 64);⏎    }⏎    set_cut
# Outside the proofs: that a save which is on the drive goes on when its machine has gone. The compiled test looks at the job then.
~rv_shell ¦ w4-save-owner-lost ¦         } else if job.kind != JOB_SUSPEND && source != job.source_owner && job.phase != 10 ¦         } else if source != job.source_owner && job.phase != 10
# ---- The third review of wave 3 ----
# The checksum of the profile that a save publishes is another one than that of what it gave to the drive: the image is never loaded again.
rv_shell ¦ w5-save-profile-sum ¦         task.image.crcs[0] = crc_end(crc_more(CRC_START, heard)); ¦         task.image.crcs[0] = crc_end(crc_more(CRC_START, heard)) ^ 1;
# The same with the code's shape kept: it is begun with 0.
rv_shell ¦ w5-save-profile-from-zero ¦         task.image.crcs[0] = crc_end(crc_more(CRC_START, heard)); ¦         task.image.crcs[0] = crc_end(crc_more(0, heard));
# The one of the processors' records is another one.
rv_shell ¦ w5-save-records-sum ¦             task.image.crcs[1] = crc_end(task.image.crc); ¦             task.image.crcs[1] = crc_end(task.image.crc) ^ 1;
# It is of none of them.
rv_shell ¦ w5-save-records-none ¦             task.image.crcs[1] = crc_end(task.image.crc); ¦             task.image.crcs[1] = crc_end(CRC_START);
# A place that no processor has counts as one word less than it has.
rv_shell ¦ w5-save-records-short ¦             task.image.crc = crc_zeros(task.image.crc, 1024); ¦             task.image.crc = crc_zeros(task.image.crc, 1023);
# The one of the devices is another one.
rv_shell ¦ w5-save-devices-sum ¦         task.image.crcs[2] = crc_end(crc_zeros(used, 59776)); ¦         task.image.crcs[2] = crc_end(crc_zeros(used, 59776)) ^ 1;
# It is of the devices and what is behind them, but for the last 512 bytes.
rv_shell ¦ w5-save-devices-short ¦         task.image.crcs[2] = crc_end(crc_zeros(used, 59776)); ¦         task.image.crcs[2] = crc_end(crc_zeros(used, 59712));
# Or of the two parts in the wrong order.
rv_shell ¦ w5-save-devices-swapped ¦ crc_more(crc_more(CRC_START, devices), who) ¦ crc_more(crc_more(CRC_START, who), devices)
# `stor recover` while a job waits for its drive makes the job forget that it was refused something.
rv_shell ¦ w5-recover-forgets-why ¦             } else {⏎                shell.task.looked = 0; ¦             } else {⏎                shell.task.why = 0;⏎                shell.task.looked = 0;
# Or go on with another image than the one that it was admitted for.
rv_shell ¦ w5-recover-other-image ¦             } else {⏎                shell.task.looked = 0; ¦             } else {⏎                shell.task.image.id ^= 1;⏎                shell.task.looked = 0;
# The power of a machine that is copied is cut while a request of the copy is open, and the copy's memory given away with it.
rv_shell ¦ w5-cut-copy-undrained ¦ || copies && !drained(&disks.slots, to as u64) { ¦ || copies && to >= 64 {
# A cut that was refused after a machine was asked to stop leaves the job as if nothing had been.
rv_shell ¦ w5-cut-refused-goes-on ¦         if shell.task.why == 0 {⏎            shell.task.why = IT_ENDED;⏎        } ¦         if shell.task.why != 0 {⏎            shell.task.why = IT_ENDED;⏎        }
# Or it is only marked, and not taken back where it still can be.
rv_shell ¦ w5-cut-refused-not-back ¦             shell.task.why = IT_ENDED;⏎        }⏎        let _ = cancel_job(&mut shell.job);⏎        return; ¦             shell.task.why = IT_ENDED;⏎        }⏎        return;
# What a discard read of a machine's memory stays in the working memory.
rv_shell ¦ w5-drop-not-wiped ¦             // It was a machine's memory.⏎            fork_wipe(&mut disks.volumes.work.words); ¦             // It was a machine's memory.
# It is wiped only if all was right.
rv_shell ¦ w5-drop-wiped-if-right ¦         if went != GOES_ON {⏎            // It was ¦         if went == WENT {⏎            // It was
# Only the first processor of a machine goes to its copy.
rv_shell ¦ w5-clone-one-processor ¦ to: to as u64, count: vms.vcpus[to], from_base: vms.base[from] ¦ to: to as u64, count: 1, from_base: vms.base[from]
# Only the first processor of a machine that is restored comes back.
rv_shell ¦ w5-restore-one-processor ¦ to: to as u64, count: vms.vcpus[to], from_base: 0, ¦ to: to as u64, count: 1, from_base: 0,
# A restored machine is asked the question whose answer may be in its memory.
rv_shell ¦ w5-restore-asked-again ¦         task.asked = next_challenge(task.asked, now);⏎        identity_ask(hw, to, 3, task.asked);⏎        let_through(wires, task.plan ¦         task.asked = next_challenge(0, task.asked);⏎        identity_ask(hw, to, 3, task.asked);⏎        let_through(wires, task.plan
# After each processor's record the turn counts one more, so every other processor of a copy has none.
rv_shell ¦ w5-clone-skips-in-turn ¦         shell.task.since = if blocked { 0 } else { shell.task.since }; ¦         shell.task.since = if blocked { 0 } else { shell.task.since };⏎        if at == 9 && shell.task.step != LET_GO && shell.task.fork.at != 0 {⏎            shell.task.fork.at = shell.task.fork.at.wrapping_add(1);⏎        }
# The step itself does.
rv_vm ¦ w5-clone-skips-in-step ¦         return FORK_MORE;⏎    }⏎    if hw_word_get(hw, owner_at(fork.from, OWNER_CUT_OF)) != fork.job { ¦         fork.at += 1;⏎        return FORK_MORE;⏎    }⏎    if hw_word_get(hw, owner_at(fork.from, OWNER_CUT_OF)) != fork.job {
# The places of the copy's processors are taken for another job.
rv_shell ¦ w5-clone-place-of-other ¦         job: job.generation, from: from as u64, to: to as u64, ¦         job: job.target_owner, from: from as u64, to: to as u64,
# Or a turn goes on with those of another.
rv_shell ¦ w5-clone-place-changes ¦         shell.task.since = if blocked { 0 } else { shell.task.since }; ¦         shell.task.since = if blocked { 0 } else { shell.task.since };⏎        if at == 9 {⏎            shell.task.fork.job = shell.job.generation;⏎        }
# The job goes on for the owner that the copy's place had before the copy came to run.
rv_shell ¦ w5-clone-owner-before ¦     let_through(wires, to, owner, forgotten, FRESH);⏎    mark(vms, to as usize, RUNNING);⏎    job.target_owner = vms.owner[to as usize]; ¦     let_through(wires, to, owner, forgotten, FRESH);⏎    job.target_owner = vms.owner[to as usize];⏎    mark(vms, to as usize, RUNNING);
# Whoever is in the copy's place by then counts as the copy.
rv_shell ¦ w5-clone-any-owner ¦         if copy != job.target_owner { ¦         if copy == 0 {
# A clone that was refused something is told as done.
rv_shell ¦ w5-told-though-refused ¦     let done = !undone && shell.task.why == 0; ¦     let done = !undone && shell.task.why <= NOT_UP;
# While a job waits for its drive the uplink reads the inventory anew, so the job goes on with another one.
rv_shell ¦ w5-uplink-with-job ¦ (stage == WAY_WAITS || stage == WAY_OPEN) || shell.job.kind != 0 { ¦ (stage == WAY_WAITS || stage == WAY_OPEN) || shell.job.kind > 8 {
# A machine is resumed with a disk of another ID than the one that it has.
rv_shell ¦ w5-resume-other-disk ¦     plan.machine = bank[at];⏎    plan.id = bank[at + 9];⏎    image.own = true; ¦     plan.machine = bank[at];⏎    plan.id = bank[at + 7];⏎    image.own = true;
# Or as a machine with another ID.
rv_shell ¦ w5-resume-other-machine ¦     plan.machine = bank[at];⏎    plan.id = bank[at + 9];⏎    image.own = true; ¦     plan.machine = bank[at + 7];⏎    plan.id = bank[at + 9];⏎    image.own = true;
# ---- What a published header says of its machine, and which processors of a copy count (4th review of W3) ----
# The header says one processor, whatever the machine has: the loader refuses the image of any larger one, whose machine is suspended by it.
rv_shell ¦ w6-head-one-cpu ¦     h[HEAD_CPUS] = row[3]; ¦     h[HEAD_CPUS] = 1;
# The same after the checksums, just before it is sealed.
rv_shell ¦ w6-head-one-cpu-late ¦     head_seal(h);⏎    // One that ¦     h[HEAD_CPUS] = 1;⏎    head_seal(h);⏎    // One that
# Only a machine with more than 32 of them is said to have 32.
rv_shell ¦ w6-head-cpus-capped ¦     h[HEAD_CPUS] = row[3]; ¦     h[HEAD_CPUS] = if row[3] > 32 { 32 } else { row[3] };
# The size is another one than the machine's.
rv_shell ¦ w6-head-size ¦     h[HEAD_MIB] = row[2]; ¦     h[HEAD_MIB] = 2048;
# The root is left out, so that a machine with a disk would come back without one.
rv_shell ¦ w6-head-no-root ¦     h[HEAD_ROOT] = root;⏎ ¦     h[HEAD_ROOT] = NO_ROOT;⏎
# The state is said to be in the root.
rv_shell ¦ w6-head-state-in-root ¦     h[HEAD_STATE] = state; ¦     h[HEAD_STATE] = root % 128;
# The disk is as large as its ID says.
rv_shell ¦ w6-head-disk-size ¦     h[HEAD_SECTORS] = if with { row[10] } else { 0 }; ¦     h[HEAD_SECTORS] = if with { row[9] } else { 0 };
# A machine without a disk is said to have a small one.
rv_shell ¦ w6-head-disk-for-none ¦     h[HEAD_SECTORS] = if with { row[10] } else { 0 }; ¦     h[HEAD_SECTORS] = if with { row[10] } else { 1 };
# The copy's source is another machine.
rv_shell ¦ w6-head-source ¦     h[HEAD_SOURCE] = row[4]; ¦     h[HEAD_SOURCE] = row[0];
# The two halves of the name are the same.
rv_shell ¦ w6-head-name ¦     h[HEAD_NAME + 1] = task.image.hi; ¦     h[HEAD_NAME + 1] = task.image.lo;
# The place is the first one, whichever the machine is in.
rv_shell ¦ w6-head-place ¦     h[HEAD_SLOT] = vm; ¦     h[HEAD_SLOT] = 0;
# The image's ID is the machine's.
rv_shell ¦ w6-head-id ¦     h[HEAD_IMAGE] = task.image.id; ¦     h[HEAD_IMAGE] = row[0];
# The header is that of the machine in the next place.
rv_shell ¦ w6-head-next-machine ¦     let row = row_at(bank, (64 + vm * 64) as usize); ¦     let row = row_at(bank, (64 + (vm + 1) % 64 * 64) as usize);
# The inventory has the image by another name than the header.
rv_shell ¦ w6-head-other-name ¦     match end_saving(disks, hw, task.image.lo, task.image.hi) { ¦     match end_saving(disks, hw, task.image.hi, task.image.lo) {
# A machine that is suspended by any image counts as suspended by this one, whose header nobody wrote.
rv_shell ¦ w6-suspended-by-any ¦     id != 0 && bank[at + 6] == 1 && bank[at + 7] == id ¦     id != 0 && bank[at + 6] == 1
# The loader goes on with an image of another number of processors than the inventory has.
rv_shell ¦ w6-load-any-cpus ¦  && h[HEAD_CPUS] == row[13]⏎ ¦ ⏎
# Of another place.
rv_shell ¦ w6-load-any-place ¦  && h[HEAD_SLOT] == row[6] ¦
# With another root.
rv_shell ¦ w6-load-any-root ¦  && h[HEAD_ROOT] == row[8] ¦
# With a disk of another size.
rv_shell ¦ w6-load-any-disk ¦ ⏎        && h[HEAD_SECTORS] == sectors ¦
# The image's row says one processor, though the header is right.
rv_volumes ¦ w6-row-one-cpu ¦     row[12] = its[2];⏎    row[13] = its[3];⏎    row[14] = 1; ¦     row[12] = its[2];⏎    row[13] = 1;⏎    row[14] = 1;
# Or no disk size.
rv_volumes ¦ w6-row-no-disk-size ¦     row[11] = if with { its[10] } else { 0 };⏎    row[12] = its[2];⏎    row[13] = its[3]; ¦     row[11] = 0;⏎    row[12] = its[2];⏎    row[13] = its[3];
# The draft that is published has the image by another name.
rv_area ¦ w6-saved-other-name ¦ end_save(&mut disks.volumes.work.draft, lo, hi, sum) ¦ end_save(&mut disks.volumes.work.draft, hi, lo, sum)
# A copy's last processor counts though it was not handed over.
rv_vm ¦ w6-hand-last-lost ¦         if !hand_over(hw, fork, heard, record) { ¦         if !hand_over(hw, fork, heard, record) && fork.at != fork.count {
# Or the ones before the last.
rv_vm ¦ w6-hand-first-lost ¦         if !hand_over(hw, fork, heard, record) { ¦         if !hand_over(hw, fork, heard, record) && fork.at == fork.count {
# Only the last is handed over at all.
rv_vm ¦ w6-hand-only-last ¦         if !hand_over(hw, fork, heard, record) { ¦         if fork.at >= fork.count && !hand_over(hw, fork, heard, record) {
# The one after it is handed over in its place.
rv_vm ¦ w6-hand-other ¦         if !hand_over(hw, fork, heard, record) { ¦         fork.at = fork.at % 64 + 1;⏎        if !hand_over(hw, fork, heard, record) {
# The record of a processor that did not give it is taken as it is.
rv_vm ¦ w6-hand-unasked ¦ export(hw, p, fork.from, k, fork.job, r) && set_aside(hw, fork.from, k, fork.job) ¦ (export(hw, p, fork.from, k, fork.job, r) || k > 0) && set_aside(hw, fork.from, k, fork.job)
# The copy's processor refuses its record, or can't build a VMCS of it, and that is not heeded.
rv_vm ¦ w6-hand-refused ¦ && import(hw, p, fork, r) ¦ && (import(hw, p, fork, r) || true)
# ---- Who counts a processor, and which place a header names (5th review of W3) ----
# The copy's processor is never given its record.
rv_vm ¦ w7-hand-export-only ¦  && adopt(hw, fork.to, k, fork.job) && import(hw, p, fork, r) ¦  && adopt(hw, fork.to, k, fork.job)
# The one that takes it is of the machine that is copied, and not of its copy.
rv_vm ¦ w7-hand-to-itself ¦ && import(hw, p, fork, r) ¦ && { fork.to = fork.from; import(hw, p, fork, r) }
# It takes it for another job.
rv_vm ¦ w7-hand-other-job ¦ && import(hw, p, fork, r) ¦ && { fork.job = fork.count; import(hw, p, fork, r) }
# Always the first one takes it.
rv_vm ¦ w7-hand-to-first ¦ && import(hw, p, fork, r) ¦ && { fork.at = 1; import(hw, p, fork, r) }
# Stricter: the next processor's record is asked for, and `import` refuses it for this one. No clone would come to its end. The compiled test catches this.
~rv_vm ¦ w7-hand-next-record ¦     let k = fork.at - 1;⏎    export( ¦     let k = fork.at % 64;⏎    export(
# The import works on the processor after the one that the step is at.
rv_vm ¦ w7-import-next-processor ¦     let k = fork.at - 1;⏎    let generation ¦     let k = fork.at % 64;⏎    let generation
# Outside the proofs: whose mailbox it is, is a shared word. The import itself works for another machine than the step's. The compiled test catches this.
~rv_vm ¦ w7-import-other-machine ¦     let vm = fork.to; ¦     let vm = (fork.to + 1) % 64;
# Outside the proofs: which job a mailbox is for, is a shared word. The import itself takes the job that it finds there for the step's. The compiled test has another job's try refused.
~rv_vm ¦ w7-import-any-job ¦     let generation = fork.job;⏎    let count ¦     let generation = mail(hw, k, MAIL_JOB);⏎    let count
# A step that failed says that there is more.
rv_vm ¦ w7-hand-failed-more ¦         if !hand_over(hw, fork, heard, record) {⏎            return FORK_STATE; ¦         if !hand_over(hw, fork, heard, record) {⏎            return FORK_MORE;
# A refused part of the record is counted by the import itself.
rv_vm ¦ w7-import-counts-refused ¦         if !exchange(hw, k, PART_IN + part) {⏎            clear_sent(hw, k); ¦         if !exchange(hw, k, PART_IN + part) {⏎            fork.at += 1;⏎            clear_sent(hw, k);
# It says yes without having counted.
rv_vm ¦ w7-import-not-counted ¦     clear_values(hw, k);⏎    fork.at += 1;⏎    true ¦     clear_values(hw, k);⏎    true
# Outside the proofs: a byte at the reset's port without its bit ends the machine (`vm-reboot.py --part bare` sees it).
~rv_vm ¦ reset-any-byte ¦ port == RESET_PORT && size == 1 && bit(regs.rax, RESET_BIT) { ¦ port == RESET_PORT && size == 1 {
# Outside the proofs: a machine that asks for a reset counts as one that crashed, and is not started again (`vm-reboot.py --part root` sees it).
~rv_vm ¦ reset-as-crash ¦         return WHY_AGAIN; ¦         return WHY_RESET;
# Outside the proofs: what the processor answered is a shared word, of which nothing is assumed. The import goes on after a part that was refused. The compiled test of a copy's processors catches this.
~rv_vm ¦ w7-import-part-refused ¦         if !exchange(hw, k, PART_IN + part) { ¦         if !exchange(hw, k, PART_IN + part) && done > 8 {
# Outside the proofs: whose registers they are is in shared words. The copy's own processor is asked for the record. The compiled test catches this.
~rv_vm ¦ w7-hand-from-copy ¦ export(hw, p, fork.from, k, fork.job, r) && set_aside ¦ export(hw, p, fork.to, k, fork.job, r) && set_aside
# Equivalent: a mailbox that was not set aside still has the job, and `adopt` refuses it.
~rv_vm ¦ w7-hand-aside-unheard ¦ set_aside(hw, fork.from, k, fork.job) && adopt( ¦ (set_aside(hw, fork.from, k, fork.job) || true) && adopt(
# Equivalent: one that was not adopted has no job, and `import` refuses it.
~rv_vm ¦ w7-hand-adopt-unheard ¦  && adopt(hw, fork.to, k, fork.job) && import ¦  && (adopt(hw, fork.to, k, fork.job) || true) && import
# A resumed or restored machine goes on with a processor that refused its registers.
rv_shell ¦ w7-load-refused ¦ || !import(hw, heard, &mut step, record) { ¦ || !(import(hw, heard, &mut step, record) || true) {
# Just its last one.
rv_shell ¦ w7-load-last-refused ¦ || !import(hw, heard, &mut step, record) { ¦ || !import(hw, heard, &mut step, record) && k + 1 != task.fork.count {
# A save begins of a machine whose row names another place than the one that it is in: the loader would refuse its image.
rv_volumes ¦ w7-save-any-place ¦ == 0 || bank[(64 + slot * 64 + 1) as usize] != slot {⏎        return Change::Absent;⏎    }⏎    let m = 64 + slot * 64;⏎    let its = row_at(bank, m);⏎    if its[6] != 0 {⏎        return Change::Sealed;⏎    }⏎    if its[8] == 1 { ¦ == 0 {⏎        return Change::Absent;⏎    }⏎    let m = 64 + slot * 64;⏎    let its = row_at(bank, m);⏎    if its[6] != 0 {⏎        return Change::Sealed;⏎    }⏎    if its[8] == 1 {
# Or it ends of one.
rv_volumes ¦ w7-saved-any-place ¦  || its[1] != head[16] - 1 { ¦  {
# The image's row names the place after it.
rv_volumes ¦ w7-row-next-place ¦     row[6] = its[1];⏎    row[7] = head[24] - 1; ¦     row[6] = head[16];⏎    row[7] = head[24] - 1;
# The loader looks whether the header is the image's, and goes on though it is not, for machines in place 0.
rv_shell ¦ w7-load-other-header ¦     if !head_check(h) || !head_is(h, &row, area) { ¦     if !head_check(h) || !head_is(h, &row, area) && row[6] != 0 {
# The loader compares the header with the row of another image than the one that it is to load. This one keeps the code's shape, and dies by the missing fact; the one above dies by a
# missing name, and where the prover gives up.
rv_shell ¦ w7-load-other-row ¦     let row = row_at(&disks.volumes.work.graph, at as usize);⏎    if !get_header( ¦     let row = row_at(&disks.volumes.work.graph, 7296);⏎    if !get_header(
# A card that ratvisor stopped itself is said to have failed.
rv_shell ¦ card-stopped-failed ¦     if stopped {⏎        return CARD_STOPPED; ¦     if stopped {⏎        return CARD_FAILED;
# So is one that ratvisor never touched, as the uplink is for another card.
rv_shell ¦ card-unused-failed ¦     if generation == 0 { CARD_UNUSED } else { CARD_FAILED } ¦     if generation == 0 { CARD_FAILED } else { CARD_FAILED }
# One that failed is said to be only unused.
rv_shell ¦ card-failed-unused ¦     if generation == 0 { CARD_UNUSED } else { CARD_FAILED } ¦     if generation == 0 { CARD_UNUSED } else { CARD_UNUSED }
# A card that serves an access port is said to be a trunk's.
rv_shell ¦ card-runs-as-trunk ¦         return if role < 3 { role } else { CARD_FAILED }; ¦         return if role < 3 { 2 } else { CARD_FAILED };
# The firmware's card is said to do NAT while the graph has an uplink.
rv_shell ¦ card-firmware-nat ¦         return if wanted == PRIVATE { 0 } else { CARD_UNUSED }; ¦         return if wanted == PRIVATE { 0 } else { 0 };
# Outside the proofs: what is printed. `net status` does not hear that the card was stopped, and says that it failed. The compiled test reads the words.
~rv_shell ¦ net-says-stopped-failed ¦ its.stopped, nic_generation(hw), its.wanted); ¦ false, nic_generation(hw), its.wanted);
# Outside the proofs: what is printed. It takes it that ratvisor touched every card. The compiled test reads the words.
~rv_shell ¦ net-says-unused-failed ¦ its.stopped, nic_generation(hw), its.wanted); ¦ its.stopped, 1, its.wanted);
# Outside the proofs: what is printed. The role as it is set is said to be the one that the card has. The compiled test reads the words.
~rv_shell ¦ net-says-role-as-set ¦     add_role(line, does);⏎ ¦     add_role(line, if wanted == PRIVATE { 0 } else if wanted == ACCESS { 1 } else { 2 });⏎
# Outside the proofs: what is printed. The kind of the card that the uplink was made for, and not of the one that is there. The compiled test reads the words.
~rv_shell ¦ net-says-saved-profile ¦ b"  its device and vendor", its.profile); ¦ b"  its device and vendor", wires.graph.uplink.profile);
# Outside the proofs: what is printed. The link is said to be up only if the way is open. The compiled test reads the words.
~rv_shell ¦ net-says-link-of-way ¦ put_text(hw, if its.link { ¦ put_text(hw, if its.stage == WAY_OPEN {
# Outside the proofs: what is printed. The frames that were lost are said to be refused. The compiled test reads the numbers.
~rv_shell ¦ net-says-lost-as-refused ¦ b"  frames refused from the wire since the start: ", wires.wire_refused); ¦ b"  frames refused from the wire since the start: ", wires.wire_full);
# A card that did not start is said to have been stopped by ratvisor.
rv_shell ¦ card-no-start-stopped ¦     if failed {⏎        return CARD_FAILED; ¦     if failed {⏎        return CARD_STOPPED;
# Outside the proofs: what is printed. `net status` does not ask the driver whether the card did not start. The compiled test has the driver's own code fail to start one.
~rv_shell ¦ net-says-no-start-stopped ¦ nic_failed(hw), its.stopped, nic_generation(hw), its.wanted); ¦ false, its.stopped, nic_generation(hw), its.wanted);
# Outside the proofs: what is printed. An address is said to be on its way though no router is asked. The compiled test reads the words.
~rv_shell ¦ net-says-no-address-yet ¦     } else if does == 0 && its.wanted == PRIVATE { ¦     } else if true {
# A card that did not start is one that ratvisor stopped, once it is stopped again.
rv_nic ¦ nic-failure-forgotten ¦     } else if state == FAILED {⏎        FAILED ¦     } else if state == FAILED {⏎        QUIET
# One that did not stop may be used again after the next stop.
rv_nic ¦ nic-dead-made-quiet ¦     if state == DEAD {⏎        DEAD ¦     if state == DEAD {⏎        QUIET
# One that ratvisor stopped is said not to have started.
rv_nic ¦ nic-stop-is-failure ¦     } else {⏎        QUIET⏎ ¦     } else {⏎        FAILED⏎
# Outside the proofs: the driver's own words, of which nothing is assumed (docs/INTERFACES.md). A start that failed is noted as a stop. The compiled test reads the state and the words.
~rv_nic ¦ nic-no-start-noted-quiet ¦ state_word(FAILED, NAT, generation + 1) ¦ state_word(QUIET, NAT, generation + 1)
# Outside the proofs, for the same reason: the driver does not say that a card failed. The compiled test asks it.
~rv_nic ¦ nic-never-failed ¦     hw_word_get(hw, STATE) % 256 == FAILED⏎} ¦     hw_word_get(hw, STATE) % 256 == NEW⏎}

# ---- Which microcode update a processor gets (issue #17) ----

# A no-op control: the doc comment of `sum` only.
~rv_microcode ¦ mc-control ¦ /// The sum of `count` words ¦ /// The total of `count` words
# A name that only starts like Intel's is taken for Intel's.
rv_microcode ¦ mc-vendor-first ¦ vendor[0] == 0x756e_6547 && vendor[1] == 0x4965_6e69 && vendor[2] == 0x6c65_746e ¦ vendor[0] == 0x756e_6547 && vendor[1] == 0x4965_6e69
# The registers of the name are in the order EBX, ECX, EDX.
rv_microcode ¦ mc-vendor-order ¦ vendor[1] == 0x4965_6e69 && vendor[2] == 0x6c65_746e ¦ vendor[2] == 0x4965_6e69 && vendor[1] == 0x6c65_746e
# Another vendor's processor is given an update.
rv_microcode ¦ mc-any-vendor ¦ if !is_intel(&seen.vendor) || seen.platform >= 8 ¦ if seen.platform >= 8
# Revisions are compared without their sign, so one with bit 31 is the newest.
rv_microcode ¦ mc-rank-unsigned ¦ if revision < 0x8000_0000 { revision + 0x8000_0000 } else { revision - 0x8000_0000 } ¦ revision
# An update of the old form, with sizes of 0, is taken for 2000 bytes.
rv_microcode ¦ mc-old-size ¦     if file[at + 7] == 0 { 512 } else { (file[at + 8] / 4) as usize } ¦     if file[at + 7] == 0 { 500 } else { (file[at + 8] / 4) as usize }
# Its size is taken from the wrong word.
rv_microcode ¦ mc-size-other-word ¦ { (file[at + 8] / 4) as usize } ¦ { (file[at + 9] / 4) as usize }
# The header is not counted with the data.
rv_microcode ¦ mc-body-no-header ¦ { 12 + (file[at + 7] / 4) as usize } ¦ { (file[at + 7] / 4) as usize }
# A header that is cut off by one word is read.
rv_microcode ¦ mc-header-cut ¦     if file.len() - at < 12 { ¦     if file.len() - at < 11 {
# Any version of the header is taken.
rv_microcode ¦ mc-version-any ¦ if file[at] != 1 || file[at + 5] != 1 { ¦ if file[at + 5] != 1 {
# Any version of the loader is taken.
rv_microcode ¦ mc-loader-any ¦ if file[at] != 1 || file[at + 5] != 1 { ¦ if file[at] != 1 {
# Data whose size is no multiple of 4 are taken.
rv_microcode ¦ mc-data-uneven ¦ (file[at + 7] % 4 != 0 || file[at + 8] % 1024 != 0) ¦ (file[at + 8] % 1024 != 0)
# An update need not be a multiple of 1024 bytes.
rv_microcode ¦ mc-total-uneven ¦ (file[at + 7] % 4 != 0 || file[at + 8] % 1024 != 0) ¦ (file[at + 7] % 4 != 0 || file[at + 8] % 512 != 0)
# Data that go beyond the update are taken.
rv_microcode ¦ mc-data-beyond ¦     body_of(file, at) <= size_of(file, at) && size_of ¦     size_of
# An update that goes beyond the file's end is taken: the processor would read what is behind it.
rv_microcode ¦ mc-file-end ¦  && size_of(file, at) <= file.len() - at ¦
# By one word.
rv_microcode ¦ mc-file-end-by-one ¦ size_of(file, at) <= file.len() - at ¦ size_of(file, at) <= file.len() - at + 1
# The platform's number is taken for its flag.
rv_microcode ¦ mc-platform-number ¦ (flags >> platform) % 2 == 1 ¦ flags == platform
# Flags of 0 fit every platform, as in Linux.
rv_microcode ¦ mc-flags-zero ¦ (flags >> platform) % 2 == 1 ¦ flags == 0 || (flags >> platform) % 2 == 1
# The table's count is not held against its size.
rv_microcode ¦ mc-table-count ¦ size - body >= 5 && size - body - 5 == file[at + body] as usize * 3 ¦ size - body >= 5 && size - body - 5 >= file[at + body] as usize * 3
# A header of the right signature is enough, whatever the platform.
rv_microcode ¦ mc-header-any-platform ¦ if file[at + 3] == signature && named(file[at + 6], platform) { ¦ if file[at + 3] == signature {
# A header of the right platform is enough: the update of another processor.
rv_microcode ¦ mc-header-any-signature ¦ if file[at + 3] == signature && named(file[at + 6], platform) { ¦ if named(file[at + 6], platform) {
# The table is not looked at.
rv_microcode ¦ mc-table-never ¦     if !tabled(file, at) {⏎        return false; ¦     if !tabled(file, at) || true {⏎        return false;
# The table's last entry is left out.
rv_microcode ¦ mc-table-last ¦     while n < count {⏎        let entry ¦     while n + 1 < count {⏎        let entry
# An entry is taken for the platform after its own.
rv_microcode ¦ mc-entry-next-platform ¦             && named(file[entry + 1], platform) ¦             && named(file[entry + 1], (platform + 1) % 8)
# An entry's checksum is not looked at.
rv_microcode ¦ mc-entry-sum ¦ .wrapping_add(file[entry + 2]) == own ¦ .wrapping_add(file[entry + 2]) == own || file[entry] == signature
# The checksum leaves out the last word.
rv_microcode ¦ mc-sum-last ¦     while n < count {⏎        total ¦     while n + 1 < count {⏎        total
# It starts one word late.
rv_microcode ¦ mc-sum-first ¦     let mut n: usize = 0;⏎    while n < count {⏎        total ¦     let mut n: usize = 1;⏎    while n < count {⏎        total
# The checksum of the data is not looked at.
rv_microcode ¦ mc-whole-body ¦     if sum(file, at, body) != 0 {⏎        return false; ¦     if sum(file, at, body) != 0 && size != body {⏎        return false;
# The table's is not.
rv_microcode ¦ mc-whole-table ¦ tabled(file, at) && sum(file, at + body, size - body) == 0 ¦ tabled(file, at)
# A damaged header ends the walk, and nobody hears of it, nor of any damage before it.
rv_microcode ¦ mc-header-unsaid ¦             found.damaged = 1;⏎            break; ¦             found.damaged = 0;⏎            break;
# The place of a damaged update is kept as the newest one's: that is loaded under a good one's name.
rv_microcode ¦ mc-damaged-place ¦             if !whole(file, at) {⏎                found.damaged = 1; ¦             if !whole(file, at) {⏎                found.damaged = 1;⏎                best = at;
# A damaged update is passed over, and nobody hears of it.
rv_microcode ¦ mc-damaged-unsaid ¦             if !whole(file, at) {⏎                found.damaged = 1; ¦             if !whole(file, at) {⏎                found.damaged = 0;
# An update for platform 0 is given to every platform.
rv_microcode ¦ mc-platform-0 ¦         if meant(file, at, signature, platform) { ¦         if meant(file, at, signature, 0) {
# The first that fits is taken, and not the newest.
rv_microcode ¦ mc-first-not-newest ¦ found.any == 0 || rank(file[at + 1]) > rank(found.revision) ¦ found.any == 0 || rank(file[at + 1]) % 1 > rank(found.revision)
# The last that fits is.
rv_microcode ¦ mc-last-not-newest ¦ found.any == 0 || rank(file[at + 1]) > rank(found.revision) ¦ found.any == 0 || rank(file[at + 1]) >= rank(found.revision) % 1
# The oldest is.
rv_microcode ¦ mc-oldest ¦ rank(file[at + 1]) > rank(found.revision) ¦ rank(file[at + 1]) < rank(found.revision)
# The newest one's place is not kept: the first is loaded under its name.
rv_microcode ¦ mc-place-first ¦                 best = at;⏎ ¦                 if best == 0 {⏎                    best = at;⏎                }⏎
# The date is another word.
rv_microcode ¦ mc-date ¦ found.date = file[at + 2]; ¦ found.date = file[at + 3];
# The walk passes over 1024 bytes after each update.
rv_microcode ¦ mc-walk-far ¦         at += size_of(file, at); ¦         at += size_of(file, at) + 256;
# The file's last 1024 bytes are not looked at.
rv_microcode ¦ mc-walk-last ¦     while at < file.len() { ¦     while at + 256 < file.len() {
# The same revision is loaded again.
rv_microcode ¦ mc-same-again ¦ rank(found.revision) > rank(revision) { ¦ rank(found.revision) >= rank(revision) {
# An older one is loaded.
rv_microcode ¦ mc-older ¦ rank(found.revision) > rank(revision) { ¦ rank(found.revision) >= rank(revision) % 1 {
# The processor is given the header's address and not the data's.
rv_microcode ¦ mc-address-header ¦ { best as u64 * 4 + 48 } ¦ { best as u64 * 4 + 16 }
# The place is counted in words.
rv_microcode ¦ mc-address-words ¦ { best as u64 * 4 + 48 } ¦ { best as u64 + 48 }
# Nothing is ever loaded.
rv_microcode ¦ mc-never ¦     choose(file, seen.signature, seen.platform, seen.revision, found)⏎ ¦     choose(file, seen.signature, seen.platform, 0x7fff_ffff, found)⏎
# A file that is not there is said to be without good updates.
rv_microcode ¦ mc-verdict-no-file ¦     } else if words == 0 {⏎        NO_FILE ¦     } else if words == 0 {⏎        NOT_THERE
# An update that was not taken is said to be loaded.
rv_microcode ¦ mc-verdict-taken ¦     } else if now == found.revision {⏎        LOADED ¦     } else if now == found.revision || now == before.revision {⏎        LOADED
# One that is no newer is said not to be taken.
rv_microcode ¦ mc-verdict-same ¦ rank(found.revision) <= rank(before.revision) ¦ rank(found.revision) < rank(before.revision)
# The last processor's revision is not looked at.
rv_microcode ¦ mc-others-last ¦     while n < cpus { ¦     while n + 1 < cpus {
# Those that are alike are counted.
rv_microcode ¦ mc-others-alike ¦ if revisions[n as usize] != own { ¦ if revisions[n as usize] == own {
# Outside the proofs: what is said goes to the serial port. A damaged file is not mentioned. The compiled test catches this.
~rv_microcode ¦ mc-say-damaged ¦     if found.damaged != 0 { ¦     if found.damaged != 0 && what == NOT_THERE {
# Outside the proofs: what is said goes to the serial port. Processors that differ are not mentioned. The compiled test catches this.
~rv_microcode ¦ mc-say-differ ¦         if differ != 0 { ¦         if differ > 512 {

# ---- The file's end, and what is said after the last load (review of issue #17) ----
# The words may be one more than the file has: a word that is only begun is given as a whole one.
rv_microcode ¦ mc-word-begun ¦     if file.len() as u64 != bytes / 4 { ¦     if file.len() as u64 > bytes / 4 + 1 {
# They may be any that are fewer: an update further on, which may be newer, is not looked at.
rv_microcode ¦ mc-words-fewer ¦     if file.len() as u64 != bytes / 4 { ¦     if file.len() as u64 > bytes / 4 {
# Words that are not the file's are refused, and nobody hears of it.
rv_microcode ¦ mc-words-unsaid ¦ any: 0, damaged: 1 }; ¦ any: 0, damaged: 0 };
# Bytes that are no whole word are left out, and nobody hears of it.
rv_microcode ¦ mc-rest-unsaid ¦     if bytes % 4 != 0 {⏎        found.damaged = 1; ¦     if bytes % 4 != 0 {⏎        found.damaged = 0;
# Not if it is one byte.
rv_microcode ¦ mc-rest-of-one ¦     if bytes % 4 != 0 {⏎ ¦     if bytes % 4 > 1 {⏎
# Every file is said to be damaged.
rv_microcode ¦ mc-rest-always ¦     if bytes % 4 != 0 {⏎ ¦     if bytes % 4 != 4 {⏎
# What comes whole before such a rest is not loaded.
rv_microcode ¦ mc-rest-drops-all ¦     offset⏎} ¦     if bytes % 4 != 0 { 0 } else { offset }⏎}
# Outside the proofs: what is said goes to the serial port. A file of less than one word is said not to be there. The compiled test catches this.
~rv_microcode ¦ mc-say-no-file ¦ if bytes % 4 == 0 { bytes / 4 } else { bytes / 4 + 1 } ¦ if bytes % 4 == 0 { bytes / 4 } else { bytes / 4 }
# Outside the proofs: what is said goes to the serial port. Loads that were not taken are not mentioned if there was only one. The compiled test catches this.
~rv_microcode ¦ mc-say-refused ¦     if refused != 0 { ¦     if refused > 1 {
# ---- The CD drive and the firmware (rv-021) ----
# **What is read of the CD is of the volume after the one in the drive.**
rv_area ¦ cd-next-volume ¦         return read_cd(disks, hw, mark - 1, sector, ¦         return read_cd(disks, hw, mark % 128, sector,
# The same where the inventory is there.
rv_area ¦ cd-next-volume-lent ¦     let did = read_cd(disks, hw, mark - 1, sector, ¦     let did = read_cd(disks, hw, mark % 128, sector,
# Another machine's CD drive is read.
rv_area ¦ cd-of-another ¦     let mark = disks.cd[vm as usize]; ¦     let mark = disks.cd[(vm as usize + 1) % 64];
# A read that failed is said to have gone well.
rv_area ¦ cd-failure-hidden ¦     let count = bytes / 512;⏎    if !fetch_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count) {⏎        return false; ¦     let count = bytes / 512;⏎    if !fetch_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count) {⏎        return true;
# The sector after the one that was asked for is read.
rv_area ¦ cd-next-sector ¦     let count = bytes / 512;⏎    if !fetch_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector, count) {⏎        return false; ¦     let count = bytes / 512;⏎    if !fetch_all(&mut disks.volumes, hw, &mut disks.slots, vol, sector + 1, count) {⏎        return false;
# The rings of machine N's CD drive have the same place as those of machine N + 32.
rv_vm ¦ cd-turns-shared ¦ if ring == CD { 192 + vm % 64 } ¦ if ring == CD { 192 + vm % 32 }
# **What was read goes to a machine that stopped, or whose driver began anew, meanwhile.**
rv_vm ¦ cd-give-after-reset ¦ || !ring_live(hw, turns, vm, CD, anew) { ¦ {
# A request whose header lies past the machine's memory is read.
rv_vm ¦ cd-header-outside ¦     if size < 16 || header > size - 16 {⏎        cd_end( ¦     if size < 16 {⏎        cd_end(
# More bytes than the buffer's place has are asked for.
rv_vm ¦ cd-too-long ¦ if asked.kind != 0 || bytes > MOST_BYTES || ¦ if asked.kind != 0 ||
# Outside the proofs: what the drive says of a request is in no contract. A write is answered as a read, so what the machine meant to write is written over in its memory, and nothing on the drive.
~rv_vm ¦ cd-write-as-read ¦ if asked.kind != 0 || bytes > MOST_BYTES || ¦ if asked.kind > 1 || bytes > MOST_BYTES ||
# Outside the proofs: how large the CD is said to be is in no contract. A read past the volume's end is asked of the volumes, which refuse it (`read_cd`).
~rv_vm ¦ cd-past-end ¦ || bytes / 512 > sectors - asked.sector {⏎        cd_end( ¦ {⏎        cd_end(
# Outside the proofs: which device answers is in no contract. The drive does not say that it is only read.
~rv_vm ¦ cd-not-read-only ¦ else if dev == CD { 0x26 } ¦ else if dev == CD { 0x6 }
# **`stor attach VOL VM` with a third word attaches the volume as a disk where there is no inventory.**
rv_shell ¦ cd-word-ignored ¦     cmd == CMD_STOR_ATTACH && argc > 2 || ¦     cmd == CMD_STOR_ATTACH && argc > 3 ||
# **A machine that is suspended gets a CD drive, and goes on with a card that it was not saved with.**
rv_shell ¦ cd-to-suspended ¦     if sealed(disks, vm) {⏎        // It goes on with ¦     if false {⏎        // It goes on with
# One that is for branches only is not looked for in its own row.
rv_shell ¦ sealed-other-row ¦     vm < 64 && disks.volumes.mounted && disks.volumes.work.graph[(64 + vm * 64) as usize + 6] != 0 ¦     vm < 64 && disks.volumes.mounted && disks.volumes.work.graph[(64 + vm * 64) as usize + 7] != 0
# Outside the proofs: what is in the shared words is in no contract. A clone has the CD drive's rings of the machine that had its place before (test-regress.sh sees it).
~rv_vm ¦ cd-words-stay ¦     while word <= CD_SECTORS { ¦     while word < 64 {
# Outside the proofs: what a processor says is in no contract. A system on the firmware is told no rate where the processor's leaves end early.
~rv_vm ¦ uefi-no-rate ¦         if regs.rax < 0x15 { ¦         if regs.rax < 0xd {
# Outside the proofs: who holds a volume by its CD drive is in no contract. A volume in a CD drive can be deleted or written.
~rv_shell ¦ cd-not-held ¦ if vol < VOLUMES && cd_with(disks, vol) < 64 { ¦ if vol < VOLUMES && cd_with(disks, vol) < 1 {
# Outside the proofs: the same. The CD of a machine that runs is changed.
~rv_shell ¦ cd-while-running ¦     if vms.state[vm as usize] != STOPPED {⏎        tell_not_stopped(hw);⏎        return NOT_SO;⏎    }⏎    if sealed(disks, vm) { ¦     if sealed(disks, vm) {
MUTANTS
}

main "$@"
