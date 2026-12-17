#!/bin/sh
# Run a command in the vcfg-llvm22 image (clang-22 / llc-22) for tools/bench/canvas_run.py.
# usage: canvas_docker.sh <rw_dir> [<ro_dir> ...] -- <command ...>
#   The repo is mounted read-only at its host path (same paths inside and outside), every <rw_dir> read-write and
#   every later dir read-only (prefix ro:), host numpy from the user site-packages (the image has no numpy).
# Serialised with the shared build lock and limited to 4 CPUs / 6 GB (no swap).
set -eu
REPO=$(cd "$(dirname "$0")/../.." && pwd)
LOCK=${VCFG_DOCKER_LOCK:-/home/pavel/Desktop/ps/logs/.docker-build.lock}
IMAGE=${VCFG_LLVM_IMAGE:-vcfg-llvm22:latest}
SITE=$(python3 -c 'import numpy, pathlib; print(pathlib.Path(numpy.__file__).resolve().parents[1])')
set -- "$@"
MOUNTS="-v $REPO:$REPO:ro -v $SITE:/hostsite:ro"
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
    case "$1" in
        ro:*) d=${1#ro:}; MOUNTS="$MOUNTS -v $d:$d:ro" ;;
        *) mkdir -p "$1"; MOUNTS="$MOUNTS -v $1:$1" ;;
    esac
    shift
done
[ "${1:-}" = "--" ] || { echo "usage: $0 <rw_dir> [ro:<dir> ...] -- <command>" >&2; exit 2; }
shift
# shellcheck disable=SC2086
exec flock "$LOCK" docker run --rm --cpus=4 --memory=6g --memory-swap=6g --user "$(id -u):$(id -g)" \
    $MOUNTS -e PYTHONPATH=/hostsite -e PYTHONDONTWRITEBYTECODE=1 -e HOME=/tmp -w "$REPO" "$IMAGE" "$@"
