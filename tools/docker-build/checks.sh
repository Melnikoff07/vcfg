#!/bin/bash
# Host wrapper: runs run_checks.sh in the container on a work tree kept by build_all.sh --keep-work.
#   checks.sh <work_src> <msvc|host>
# Image: $VCFG_HOSTC_IMAGE (default ${VCFG_IMAGE:-vcfg-build:oo054-llvm18}-hostc, the build image + clang-tidy, git, sanitizer runtimes).
# Env: VCFG_DOCKER_LIMITS (default "--cpus=1.5 --memory=3g --memory-swap=3g"), VCFG_FUZZ_SECS (seconds per fuzz target, default 10),
#      VCFG_SKIP_NATIVE=1 skips the clang-tidy, ASan+UBSan and fuzz steps.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); W=$(cd "$1" && pwd)
exec docker run --rm ${VCFG_DOCKER_LIMITS:---cpus=1.5 --memory=3g --memory-swap=3g} --platform linux/amd64 -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -e VCFG_FUZZ_SECS="${VCFG_FUZZ_SECS:-10}" -e VCFG_SKIP_NATIVE="${VCFG_SKIP_NATIVE:-0}" \
  -v "$HERE:$HERE:ro" -v "$W:$W" \
  "${VCFG_HOSTC_IMAGE:-${VCFG_IMAGE:-vcfg-build:oo054-llvm18}-hostc}" bash "$HERE/run_checks.sh" "$W" "$HERE/shim/$2"
