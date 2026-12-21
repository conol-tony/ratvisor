#!/usr/bin/env bash
# Checks the logic that the proofs rest on, and leaves it in build/logic (or in $1):
#
#   base/    the toolchain's 42 libraries, already checked, and the x86 model (X86), checked here
#   full/    those, with ratvisor's own two libraries: Rv, what the contracts say, and RvModel,
#            what that means in the x86 model
#   hashes   the list of all of them, which each proving step compares with what it is given
#
# The step refuses a library with a hole or an axiom. usage: logic.sh [OUT] [--no-model]
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
source "$here/prove/env.sh"
out=$ROOT/build/logic model=1
for arg in "$@"; do
  case $arg in
    --no-model) model= ;;
    *) out=$(readlink -f -m "$arg") ;;
  esac
done
mkdir -p "$out"

logic_step() {   # logic_step FOLDER HASHES NAME=FOLDER...
  local folder=$1 hashes=$2; shift 2
  local words=() pair
  for pair in "$@"; do words+=(--logic "$pair"); done
  "$RATTLE" logic --crate-name logic --output "$folder" --threads "$THREADS" \
    --logic-hashes "$hashes" "${LOGIC_ARGS[@]}" "${words[@]}"
}

# The x86 model takes a minute or two, so it is kept until its sources change.
line=$(hash_line X86 "$X86")
# The proofs are about the model that env.sh names; another one is refused unless X86_ANY is set.
if [ "$(cut -d' ' -f2 <<< "$line")" != "$X86_HASH" ]; then
  echo "logic.sh: the x86 model in $X86 is not the one that env.sh names (X86_HASH)" >&2
  [ -n "${X86_ANY:-}" ] || exit 1
fi
{ cat "$LINUX_HASHES"; echo "$line"; } > "$out/hashes.base.new"
if ! cmp -s "$out/hashes.base.new" "$out/hashes.base" || [ ! -d "$out/base" ]; then
  rm -rf "$out/base"
  cp -RL "$CHECKED_LINUX" "$out/base"
  chmod -R u+w "$out/base"
  logic_step "$out/base" "$out/hashes.base.new" "X86=$X86"
  mv "$out/hashes.base.new" "$out/hashes.base"
else
  rm "$out/hashes.base.new"
fi

# Ratvisor's own libraries are checked again whenever this runs.
extra=("Rv=$ROOT/logic/rv/Rv")
[ -z "$model" ] || extra+=("RvModel=$ROOT/logic/model/RvModel")
cp "$out/hashes.base" "$out/hashes.new"
for pair in "${extra[@]}"; do hash_line "${pair%%=*}" "${pair#*=}" >> "$out/hashes.new"; done
rm -rf "$out/full"
cp -R --reflink=auto "$out/base" "$out/full"
logic_step "$out/full" "$out/hashes.new" "X86=$X86" "${extra[@]}"
mv "$out/hashes.new" "$out/hashes"
printf '%s\n' "X86=$X86" "${extra[@]}" > "$out/libraries"
echo "logic.sh: checked $(wc -l < "$out/hashes") libraries into $out/full"
