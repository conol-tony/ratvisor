# Source this file. It names what every proving step shares. Everything comes from the prebuilt
# Rattle toolchain, of which nothing is written, and from this repository.
RATTLE_HOME=${RATTLE_HOME:-$HOME/.rattle}
RATTLE=$RATTLE_HOME/bin/rattle
TC=$RATTLE_HOME/toolchain/root                 # the logic's sources and the prebuilt outputs
BIN=$TC/bazel-out/k8-fastbuild/bin
LIB=$BIN/library                               # core and the other standard crates, proved
THREADS=${THREADS:-4}
ROOT=$(readlink -f "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../..")
X86=${X86:-$ROOT/upstream/rattle/x86-model/x86/antt/X86}   # the x86 model's AnTT sources
# The hash of those sources at the commit that the toolchain was built from. A change upstream
# shows as a different hash.
X86_HASH=252abc0e33a81245ebbd29d99612e7e32a913b3cf7d2db1fa262f9c6b33bea56

# The memory tuning that the toolchain's own build gives every step.
export GLIBC_TUNABLES=glibc.malloc.top_pad=67108864:glibc.malloc.hugetlb=1:glibc.malloc.tcache_count=1000

# LOGIC_ARGS: "--logic NAME=FOLDER" for the 42 libraries of the toolchain's logic, in its order.
LOGIC_ARGS=()
while IFS= read -r line; do
  case $line in
    *=*) LOGIC_ARGS+=(--logic "${line%%=*}=$TC/${line#*=}") ;;
  esac
done < <(grep -A1 -x -e '--logic' "$RATTLE_HOME/toolchain/steps/verdict.args" | grep -v -x -e '--logic' -e '--')
LINUX_HASHES=$BIN/bazel/linux_logic.hashes     # one line for each of the 42
CHECKED_LINUX=$BIN/bazel/checked_linux_logic   # those libraries, checked

# hash_line NAME FOLDER: the line of a hashes file for one library, as the toolchain writes it:
# the name, the SHA-256 of the total length and then of each file followed by a zero byte, and
# the files in order.
hash_line() {
  local name=$1 folder=$2 files zero length prefix hash byte
  mapfile -t files < <(cd "$folder" && find -L . -type f -name '*.antt' | sed 's|^\./||' | LC_ALL=C sort)
  zero=$(mktemp); printf '\0' > "$zero"
  contents() { local all=() f; for f in "${files[@]}"; do all+=("$folder/$f" "$zero"); done; cat -- "${all[@]}" < /dev/null; }
  length=$(contents | wc -c)
  prefix=$(for byte in {0..7}; do printf '\\x%02x' $((length >> 8 * byte & 255)); done)
  hash=$({ printf %b "$prefix"; contents; } | sha256sum)
  rm -f "$zero"
  echo "$name" "${hash%% *}" "${files[@]}"
}
