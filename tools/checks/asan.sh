#!/usr/bin/env bash
# ASan + UBSan runner on Linux host builds (clang-18, -fsanitize=address,undefined -fno-sanitize-recover=all).
# Usage: tools/checks/asan.sh <worktree> [random-iterations, default 20000] [seed]
# Runs inside the vcfg-build docker image (1.5 CPU / 3 GB limits) unless ASAN_INSIDE=1 (already inside / host clang).
# Targets: pm4_san (plugin and classic pm4scan.c walker), profile_san (classic profile.c prof_copy), test_update_client.py.
# Exit non-zero on any sanitizer report or failed target. Build output goes to /tmp inside the container.
set -u
WT=$(cd "${1:?usage: asan.sh <worktree> [iterations] [seed]}" && pwd)
ITERS=${2:-20000}
SEED=${3:-}
IMAGE=${ASAN_IMAGE:-vcfg-build:oo054-llvm18-hostc}

if [ "${ASAN_INSIDE:-0}" != 1 ]; then
    exec docker run --rm ${VCFG_DOCKER_LIMITS:---cpus=1.5 --memory=3g --memory-swap=3g} -u "$(id -u):$(id -g)" -e HOME=/tmp -e ASAN_INSIDE=1 \
        -v "$WT":/src -w /src "$IMAGE" bash tools/checks/asan.sh /src "$ITERS" $SEED
fi

cd "$WT"
CC=${CC:-clang-18}
BIN=${ASAN_BUILD_DIR:-/tmp/vcfg_asan}
mkdir -p "$BIN"
SAN="-fsanitize=address,undefined -fno-sanitize-recover=all -O1 -g -fno-omit-frame-pointer -w"
export ASAN_OPTIONS=detect_leaks=0:abort_on_error=0:strict_string_checks=1:detect_stack_use_after_return=1
export UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
rc=0
step() { echo "=== $1"; shift; "$@" 2>&1 | tail -n 40; [ "${PIPESTATUS[0]}" -eq 0 ] || { echo "FAILED: $*"; rc=1; }; }

step "build pm4_san plugin" $CC $SAN -Iplugin/source tools/tests/san/pm4_san.c plugin/source/pm4scan.c -o "$BIN/pm4_plugin"
step "build pm4_san classic" $CC $SAN -DPM4_CLASSIC -Iclassic/source tools/tests/san/pm4_san.c classic/source/pm4scan.c -o "$BIN/pm4_classic"
step "build profile_san" $CC $SAN -Iclassic/source tools/tests/san/profile_san.c -o "$BIN/profile_san"
for t in pm4_plugin pm4_classic profile_san; do
    [ -x "$BIN/$t" ] && step "run $t" "$BIN/$t" "$ITERS" $SEED
done

# test_update_client.py needs git (part of the hostc image)
if command -v git >/dev/null 2>&1; then
    step "test_update_client.py (ASan+UBSan)" env VCFG_REQUIRE_SAN=1 python3 tools/tests/test_update_client.py
else
    echo "NOT RUN: test_update_client.py needs git, missing in this environment (rebuild the hostc image: tools/docker-build/build-images.sh)"; rc=1
fi
[ "$rc" -eq 0 ] && echo "ASAN: all targets clean" || echo "ASAN: FINDINGS or failures above"
exit $rc
