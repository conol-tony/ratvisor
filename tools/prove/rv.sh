# rv.sh -- source it after env.sh. By-hand (no Bazel) Rattle steps for a tree of crates.
#
# The caller sets:
#   OUT       folder for the outputs of user crates: OUT/NAME.{rti,rtc,rtb,rtg,contracts*,theorem,typing,verdict}
# and may set (defaults = the prebuilt 42-library linux logic):
#   HASHES    the --logic-hashes file            LOGIC    array of "--logic NAME=FOLDER" words
#   CHECKED   the --checked-logic folder         AXIOMS   array of "--axiom NAME" words
#   TRACKED=1 leave out --untracked (then a step refuses inputs whose sources changed, going by path)
#   CONST_EVAL=1 give the proving steps the dependencies' codegen interfaces (Bazel: const_eval = True)
#   RV_VERBOSE=1 print each command line
#
# Functions:
#   rv_lib NAME DIR DEP...   interface, bodies, contracts, theorem, typing  -> NAME counts as a proved library
#   rv_bin NAME DIR DEP...   bodies, theorem (with its specs), verdict      -> OUT/NAME.verdict is the executable
#   rv_trial lib|bin NAME DIR DEP... [-- theorem options]   the fast loop (--trial), cache kept in OUT/NAME.dev
# DEP is a direct dependency: a standard-library crate (core os access global alloc heap std arena bump)
# or a user crate that rv_lib built before into the same OUT.

: "${HASHES:=$LINUX_HASHES}" "${CHECKED:=$CHECKED_LINUX}" "${TRACKED:=0}" "${CONST_EVAL:=0}" "${RV_VERBOSE:=0}"
[ "${LOGIC+set}" = set ] || LOGIC=("${LOGIC_ARGS[@]}")
[ "${AXIOMS+set}" = set ] || AXIOMS=()

# The standard library: what each crate has below it (library/*/BUILD.bazel), and the link order.
declare -A STD_BELOW=([core]="" [os]="core" [access]="core os" [global]="core" [alloc]="core global"
  [heap]="core os access" [std]="core os access global alloc heap" [arena]="core" [bump]="core")
STD_ORDER=(core os access global alloc heap std arena bump)
# Sliced std crates link their untyped .theorem (the verdict type checks its own slice); arena and bump
# are not sliced, so they link their .typing, like a user library.
declare -A STD_LINKED=([core]=theorem [os]=theorem [access]=theorem [global]=theorem [alloc]=theorem
  [heap]=theorem [std]=theorem [arena]=typing [bump]=typing)

rv_is_std() { [[ -v "STD_BELOW[$1]" ]]; }
rv_file() { if rv_is_std "$1"; then echo "$LIB/$1/$1.$2"; else echo "$OUT/$1.$2"; fi; }   # rv_file CRATE EXTENSION

# rv_std_below DEP...: the standard-library crates at or below the given crates, in link order.
rv_std_below() {
  local -A seen=(); local d s
  rv__walk() { local d=$1 s
    if rv_is_std "$d"; then seen[$d]=1; for s in ${STD_BELOW[$d]}; do seen[$s]=1; done
    else while IFS= read -r s; do [ -z "$s" ] || rv__walk "$s"; done < "$OUT/$d.deps"; fi; }
  for d in "$@"; do rv__walk "$d"; done
  for s in "${STD_ORDER[@]}"; do [ -z "${seen[$s]:-}" ] || echo "$s"; done
}

# rv_user_below DEP...: the user crates at or below the given crates, dependencies first.
rv_user_below() {
  local -A seen=(); local order=() d
  rv__visit() { local d=$1 s
    rv_is_std "$d" && return 0; [ -z "${seen[$d]:-}" ] || return 0; seen[$d]=1
    while IFS= read -r s; do [ -z "$s" ] || rv__visit "$s"; done < "$OUT/$d.deps"
    order+=("$d"); }
  for d in "$@"; do rv__visit "$d"; done
  [ ${#order[@]} = 0 ] || printf '%s\n' "${order[@]}"
}

rv__run() {   # rv__run LABEL COMMAND...: time one step
  local label=$1 start end status=0; shift
  [ "$RV_VERBOSE" = 0 ] || { printf '+'; printf ' %q' "$@"; printf '\n'; } >&2
  start=$(date +%s.%N)
  "$@" || status=$?
  end=$(date +%s.%N)
  printf '  %-28s %6.1fs  exit %d\n' "$label" "$(bc <<< "$end - $start")" "$status" >&2
  return $status
}

rv__logic() { printf '%s\n' --logic-hashes "$HASHES" "${LOGIC[@]}" --checked-logic "$CHECKED" ${AXIOMS[@]+"${AXIOMS[@]}"}; }
rv__untracked() { [ "$TRACKED" = 1 ] || echo --untracked; }

# rv__antt OPTION DIR FOLDER PREFIX: "--antt|--spec NAME=FILE" for each .antt file of DIR/FOLDER.
rv__antt() {
  local opt=$1 dir=$2 folder=$3 prefix=$4 f
  [ -d "$dir/$folder" ] || return 0
  while IFS= read -r f; do printf '%s\n' "$opt" "$prefix${f#"$dir/$folder/"}=$f"; done \
    < <(find -L "$dir/$folder" -type f -name '*.antt' | LC_ALL=C sort)
}
# What the contracts step reads (Bazel: read_by_contracts): specs/, lemmas/ (as specs/Lemmas/), and
# proofs/Impls.antt + proofs/Impls/** (named ../proofs/...).
rv__specs() {
  local opt=$1 dir=$2 f
  rv__antt "$opt" "$dir" specs ""; rv__antt "$opt" "$dir" lemmas Lemmas/
  [ ! -f "$dir/proofs/Impls.antt" ] || printf '%s\n' "$opt" "../proofs/Impls.antt=$dir/proofs/Impls.antt"
  [ ! -d "$dir/proofs/Impls" ] || while IFS= read -r f; do printf '%s\n' "$opt" "../proofs/${f#"$dir/proofs/"}=$f"; done \
    < <(find -L "$dir/proofs/Impls" -type f -name '*.antt' | LC_ALL=C sort)
}

rv__root() { local f; for f in "$1/src/$2.rt" "$1/src/$2.rs"; do [ ! -f "$f" ] || { echo "$f"; return; }; done; echo "no $1/src/$2.rt" >&2; return 2; }

# rv__common NAME DIR DEP...: sets the arrays that the steps share.
rv__common() {
  name=$1 dir=$(readlink -f "$2"); shift 2; deps=("$@")
  mkdir -p "$OUT"; printf '%s\n' "${deps[@]}" > "$OUT/$name.deps"
  local d
  ifaces=() cgs=() direct=() below=() proof_cgs=()
  for d in "${deps[@]}"; do ifaces+=(--interface "$(rv_file "$d" rti)"); cgs+=(--codegen-interface "$(rv_file "$d" rtc)"); done
  [ "$CONST_EVAL" = 0 ] || proof_cgs=("${cgs[@]}")
  mapfile -t std_below < <(rv_std_below "${deps[@]}")
  mapfile -t user_below < <(rv_user_below "${deps[@]}")
  # contracts and theorem read: the std crates at or below, and the DIRECT user dependencies.
  for d in "${std_below[@]}"; do direct+=(--contracts "$(rv_file "$d" contracts)"); done
  for d in "${deps[@]}"; do rv_is_std "$d" || direct+=(--contracts "$(rv_file "$d" contracts)"); done
  # typing reads the contracts of EVERY crate below, even indirectly (it also reads each one's .contracts.layouts).
  for d in "${std_below[@]}" "${user_below[@]}"; do below+=(--contracts "$(rv_file "$d" contracts)"); done
  mapfile -t logic < <(rv__logic)
  mapfile -t untracked < <(rv__untracked)
}

rv__compile() {   # interface (+ codegen interface) and bodies (+ exported generic/inline bodies). No proofs.
  local kind=$1
  if [ "$kind" = lib ]; then
    rv__run "interface $name" "$RATTLE" interface --crate-name "$name" --threads 1 --output "$OUT/$name.rti" \
      "${ifaces[@]}" "${cgs[@]}" --codegen-output "$OUT/$name.rtc" "$root"
  fi
  rv__run "bodies $name" "$RATTLE" bodies --crate-name "$name" --threads 1 --output "$OUT/$name.rtb" \
    "${ifaces[@]}" "${cgs[@]}" --export-output "$OUT/$name.rtg" "$root"
}

rv_lib() {
  local name dir deps ifaces cgs proof_cgs direct below std_below user_below logic untracked root
  rv__common "$@"; root=$(rv__root "$dir" lib)
  echo "library $name <- ${deps[*]}" >&2
  # No old file of this crate may outlive an edit: drop every output and every cache before the first step.
  rm -rf "$OUT/$name".{rti,rtc,rtb,rtg,contracts,contracts.below,contracts.layouts,contracts.records,contracts.cache,theorem,theorem.cache,typing,typing.cache}
  rv__compile lib
  mapfile -t specs < <(rv__specs --antt "$dir")
  mapfile -t proofs < <(rv__antt --antt "$dir" proofs "")
  local libs; libs=$(IFS=,; echo "${std_below[*]}")

  # contracts: checks specs/ (+lemmas/, proofs/Impls*) and writes what OTHER crates' proofs rely on:
  #   NAME.contracts, and beside it .contracts.below (what its interface reaches below), .contracts.layouts
  #   (private layouts for typing), .contracts.records (antt's records, for the crate's own theorem and for trials).
  rm -rf "$OUT/$name.contracts" "$OUT/$name.contracts".{below,layouts,records,cache}
  rv__run "contracts $name" "$RATTLE" contracts --crate-name "$name" ${libs:+--library-crates "$libs"} \
    --output "$OUT/$name.contracts" --threads "$THREADS" "${logic[@]}" \
    "${ifaces[@]}" "${proof_cgs[@]}" "${direct[@]}" "${specs[@]}" "${untracked[@]}" "$root"

  # theorem: checks proofs/ against the crate's OWN contracts (given by --contracts, so no --spec).
  rm -rf "$OUT/$name.theorem" "$OUT/$name.theorem.cache"
  rv__run "theorem $name" "$RATTLE" theorem --crate-name "$name" --output "$OUT/$name.theorem" --threads "$THREADS" \
    "${logic[@]}" "${ifaces[@]}" "${proof_cgs[@]}" "${direct[@]}" --contracts "$OUT/$name.contracts" \
    ${RV_THEOREM_OPTIONS:-} "${proofs[@]}" "${untracked[@]}" "$root"

  # typing: type checks the theorem's MIR and how its statics start, given the contracts of every crate below.
  rm -rf "$OUT/$name.typing" "$OUT/$name.typing.cache"
  rv__run "typing $name" "$RATTLE" typing --crate-name "$name" --output "$OUT/$name.typing" --threads "$THREADS" \
    "${logic[@]}" "${below[@]}" "$OUT/$name.theorem"
}

rv_bin() {
  local name dir deps ifaces cgs proof_cgs direct below std_below user_below logic untracked root d
  rv__common "$@"; root=$(rv__root "$dir" main)
  echo "program $name <- ${deps[*]}" >&2
  rm -rf "$OUT/$name".{rtb,rtg,theorem,theorem.cache,verdict,verdict.axioms,verdict.cache}
  rv__compile bin
  mapfile -t specs < <(rv__specs --spec "$dir")
  mapfile -t proofs < <(rv__antt --antt "$dir" proofs "")

  # theorem: a program is not shared, so it skips contracts and typing: its theorem takes its specs by --spec
  # and checks its own contracts; its verdict checks its types.
  rm -rf "$OUT/$name.theorem" "$OUT/$name.theorem.cache"
  rv__run "theorem $name" "$RATTLE" theorem --crate-name "$name" --output "$OUT/$name.theorem" --threads "$THREADS" \
    "${logic[@]}" "${ifaces[@]}" "${proof_cgs[@]}" "${direct[@]}" ${RV_THEOREM_OPTIONS:-} "${proofs[@]}" "${specs[@]}" \
    "${untracked[@]}" "$root"

  # verdict: every crate's theorem, dependencies first and the program last; --bodies only guide the optimizer.
  local hints=() theorems=()
  for d in "${std_below[@]}"; do hints+=(--bodies "$(rv_file "$d" rtb)"); theorems+=("$(rv_file "$d" "${STD_LINKED[$d]}")"); done
  for d in "${user_below[@]}"; do hints+=(--bodies "$OUT/$d.rtb"); theorems+=("$OUT/$d.typing"); done
  rm -rf "$OUT/$name.verdict" "$OUT/$name.verdict.axioms" "$OUT/$name.verdict.cache"
  rv__run "verdict $name" "$RATTLE" verdict --crate-name "$name" --output "$OUT/$name.verdict" --threads "$THREADS" \
    "${logic[@]}" ${RV_VERDICT_OPTIONS:-} "${hints[@]}" --bodies "$OUT/$name.rtb" "${theorems[@]}" "$OUT/$name.theorem"
  chmod +x "$OUT/$name.verdict"
}

# rv_trial lib|bin NAME DIR DEP... [-- OPTION...]: bazel/dev.bzl by hand. One theorem step with --trial: it checks
# the crate's contracts (from --spec) and proofs, prints open goals, writes nothing, and KEEPS its cache.
rv_trial() {
  local kind=$1; shift
  local args=() extra=()
  while (($#)); do [ "$1" = -- ] && { shift; extra=("$@"); break; }; args+=("$1"); shift; done
  local name dir deps ifaces cgs proof_cgs direct below std_below user_below logic untracked root d records=()
  rv__common "${args[@]}"; root=$(rv__root "$dir" "$([ "$kind" = lib ] && echo lib || echo main)")
  local state=$OUT/$name.dev; mkdir -p "$state"
  # Drop the kept cache when the logic's list changes (dev.bzl does the same).
  cmp -s "$HASHES" "$state/logic" || { rm -rf "$state/theorem.cache"; cat "$HASHES" > "$state/logic"; }
  mapfile -t specs < <(rv__specs --spec "$dir")
  mapfile -t proofs < <(rv__antt --antt "$dir" proofs "")
  for d in "${std_below[@]}" "${user_below[@]}"; do records+=(--records "$(rv_file "$d" contracts.records)"); done
  (
    exec 9> "$state/lock"; flock 9
    rv__run "trial $name" "$RATTLE" theorem --threads "$THREADS" "${extra[@]}" --untracked --output "$state/theorem" --trial \
      --crate-name "$name" "${logic[@]}" "${ifaces[@]}" "${proof_cgs[@]}" "${direct[@]}" "${records[@]}" \
      "${specs[@]}" "${proofs[@]}" "$root"
  )
}
