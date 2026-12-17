#!/usr/bin/env bash
# libFuzzer runner: builds and runs every harness in tools/fuzz/ (-fsanitize=fuzzer,address,undefined).
# Usage: tools/checks/fuzz.sh <worktree> [seconds-per-target, default 60] [target ...]
# Runs inside the vcfg-build docker image (1.5 CPU / 3 GB limits) unless FUZZ_INSIDE=1 (already inside / host clang).
# Crashes are written to tools/fuzz/crashes/<target>/ by libFuzzer (-artifact_prefix); exit 1 if any target crashed.
set -u
WT=$(cd "${1:?usage: fuzz.sh <worktree> [seconds] [target...]}" && pwd)
SECS=${2:-60}
shift 2 2>/dev/null || shift $#
TARGETS=("$@")
IMAGE=${FUZZ_IMAGE:-vcfg-build:oo054-llvm18-hostc}

if [ "${FUZZ_INSIDE:-0}" != 1 ]; then
    exec docker run --rm ${VCFG_DOCKER_LIMITS:---cpus=1.5 --memory=3g --memory-swap=3g} -u "$(id -u):$(id -g)" -e HOME=/tmp -e FUZZ_INSIDE=1 \
        -v "$WT":/src -w /src "$IMAGE" bash tools/checks/fuzz.sh /src "$SECS" ${TARGETS[@]+"${TARGETS[@]}"}
fi

cd "$WT"
CC=${CC:-clang-18}
BIN=${FUZZ_BUILD_DIR:-/tmp/vcfg_fuzz}
mkdir -p "$BIN"
SAN="-fsanitize=fuzzer,address,undefined -fno-sanitize-recover=undefined -O1 -g -fno-omit-frame-pointer"
LS=launcher/src

# name | sources | include dirs | corpus dir | dictionary
build() {
    case "$1" in
    update_manifest) $CC $SAN -DVCFG_HOST_TEST=1 -I$LS tools/fuzz/update_manifest_fuzz.c $LS/update_client.c $LS/update_crypto.c \
        launcher/third_party/monocypher.c launcher/third_party/monocypher-ed25519.c -o "$BIN/$1" ;;
    update_http) $CC $SAN -DVCFG_HOST_TEST=1 -I$LS tools/fuzz/update_http_fuzz.c $LS/update_client.c $LS/update_crypto.c \
        launcher/third_party/monocypher.c launcher/third_party/monocypher-ed25519.c -o "$BIN/$1" ;;
    ini_kv) $CC $SAN -Iplugin/source tools/fuzz/ini_kv_fuzz.c -o "$BIN/$1" ;;
    ini_kv_classic) $CC $SAN -Iclassic/source tools/fuzz/ini_kv_fuzz.c -o "$BIN/$1" ;;
    pm4_walk) $CC $SAN -Iplugin/source tools/fuzz/pm4_walk_fuzz.c plugin/source/pm4scan.c -o "$BIN/$1" ;;
    pm4_walk_classic) $CC $SAN -Iclassic/source tools/fuzz/pm4_walk_fuzz.c classic/source/pm4scan.c -o "$BIN/$1" ;;
    *) echo "unknown target $1" >&2; return 2 ;;
    esac
}
# corpus dir / dictionary per target
corpus_of() { case "$1" in ini_kv_classic) echo ini_kv;; pm4_walk_classic) echo pm4_walk;; *) echo "$1";; esac; }
dict_of() { d=tools/fuzz/$(corpus_of "$1").dict; [ -f "$d" ] && echo "-dict=$d"; }

[ ${#TARGETS[@]} -eq 0 ] && TARGETS=(update_manifest update_http ini_kv ini_kv_classic pm4_walk pm4_walk_classic)
rc=0
for t in "${TARGETS[@]}"; do
    echo "=== $t: build"
    build "$t" || { echo "BUILD FAILED: $t"; rc=1; continue; }
    c=$(corpus_of "$t")
    seeds=tools/fuzz/corpus/$c
    work="$BIN/work_$t"; rm -rf "$work"; mkdir -p "$work" "tools/fuzz/crashes/$t"
    echo "=== $t: run ${SECS}s"
    # seeds are read-only inputs; new finds go to the scratch corpus dir
    "$BIN/$t" -max_total_time="$SECS" -rss_limit_mb=2048 -timeout=10 -print_final_stats=1 -use_value_profile=1 \
        -artifact_prefix="tools/fuzz/crashes/$t/" $(dict_of "$t") "$work" "$seeds" 2>&1 | grep -E "ERROR|SUMMARY|DONE|^#[0-9]+.*(INITED|REDUCE)$|Done|stat::(number|average|peak)|artifact|Test unit|crash-|timeout-|oom-" | tail -n 25
    [ "${PIPESTATUS[0]}" -ne 0 ] && { echo "FINDING in $t (see tools/fuzz/crashes/$t/)"; rc=1; }
done
exit $rc
