# Docker build (Linux and macOS)

Builds `vcfg.prx`, `vcfg_classic.prx` and `VCFG_v<version>.pkg` from a VCFG source tree with Docker, as a Linux
port of `build.ps1`, `classic/build.ps1` and `launcher/build_pkg.ps1`. No Windows machine is needed.

## Prerequisites

- Docker (Docker Desktop on macOS; Apple Silicon runs the amd64 build image under emulation).
- `bash`, `curl`, `git`. About 4 GB of disk for the two images.
- On macOS the source tree and the output directory must be in a directory shared with Docker Desktop (the home
  directory is shared by default).

## One-time setup

```sh
tools/docker-build/fetch-deps.sh      # fills tools/docker-build/dl/ (git-ignored)
tools/docker-build/build-images.sh    # builds the three images from dl/
```

`fetch-deps.sh [dl_dir]` downloads the OpenOrbis toolchain
`https://github.com/OpenOrbis/OpenOrbis-PS4-Toolchain/releases/download/v0.5.4/toolchain-llvm-18.tar.gz`, checks its
sha256 (`3c7cd5bb593ca74fa1c13fd59f3938dc0fc07985167f7275063019e63abe4526`) and stops if it does not match, then
clones the GoldHEN Plugins SDK at commit `bcea3c7ef01dac6d7f9f49ebf9e90fe66d86f5f7`.

`build-images.sh [dl_dir]` builds:

| Image | Default tag | Variable | Content |
|---|---|---|---|
| build | `vcfg-build:oo054-llvm18` | `VCFG_IMAGE` | Ubuntu 24.04 amd64, clang/lld 18, OpenOrbis v0.5.4, GoldHEN SDK |
| host-c | `vcfg-build:oo054-llvm18-hostc` | `VCFG_HOSTC_IMAGE` | the build image + `clang-tidy-18`, `git`, ASan/UBSan/libFuzzer runtimes (build.Dockerfile target `host-c`) |
| shaders | `vcfg-llvm22` | `VCFG_SHADER_IMAGE` | Ubuntu 24.04, `llc-22` from apt.llvm.org |

Set the same variables when calling `build_all.sh` to use other tags. `build_all.sh` passes `$VCFG_DOCKER_LIMITS` to
`docker run`, e.g. `VCFG_DOCKER_LIMITS="--cpus=1.5 --memory=3g --memory-swap=3g"`.

## Build

```sh
tools/docker-build/build_all.sh <src> <out> <version> [--regen-shaders llc-22] [--run-tests] [--keep-work] [--bench] [--dev-remote]
```

- `<src>` is any VCFG tree (a checkout or a `git worktree`). It is copied to `<out>/.work` and never written.
  `<out>` must be outside `<src>`.
- `<version>` is the PKG version: file name, `param.sfo` `APP_VER`/`VERSION` and the launcher's app version. Both
  plugins take their version from the tree's `VERSION` file, as the official scripts do; `build_inner.sh` prints a
  `WARN` when the two differ.
- `--regen-shaders llc-22` regenerates `classic/source/shaders.h` in the work copy before compiling and records in
  `<out>/shaders-regen.txt` whether it is byte-identical to the versioned header.
- `--run-tests` runs `tools/tests/test_lowmem_valve.py` and `tools/tests/test_real_traces.py` as a gate, like
  `build.ps1`. The tests call `clang.exe`/`lli.exe`; `shim/host` (default) retargets the test bitcode to Linux,
  `VCFG_TEST_SHIM=msvc` keeps the Windows arguments.
- `--bench` is the capture build of `classic/build.ps1 -Bench`: the PKG ships `vcfg_classic_bench.prx` in place of
  `vcfg_classic.prx`.
- `--dev-remote` also builds the dev classic of `classic/build.ps1 -DevRemote` (`-DVCFG_DEV_REMOTE=1`) as
  `vcfg_classic_dev.prx` / `.elf`. It is never packed into the PKG. It cannot be combined with `--bench` (exit 2).
- `--keep-work` keeps `<out>/.work`; `checks.sh <out>/.work/src host` then re-runs `tools/elf_arrays.py` and the
  tests on it.

Output in `<out>`: `vcfg.prx`, `vcfg_classic.prx` (or `vcfg_classic_bench.prx`), the matching `.elf` files,
`VCFG_v<version>.pkg` (checked with `PkgTool.Core pkg_validate`) and `build.log`, which ends with the sha256 of each
artifact. The build is reproducible: the same tree and images give the same PRX and PKG bytes in any directory.

After editing a shader, regenerate the versioned header with `tools/docker-build/regen-shaders.sh <tree>` and commit
it.

### Why llc 22.1.8

`classic/source/shaders.h` is generated from `classic/shaders/*.ll` by `llc` for gfx700. LLVM 22.1.8 reproduces the
versioned header byte for byte; LLVM 18 to 21 produce different code. apt.llvm.org only serves the latest 22.x, so
`llvm22.Dockerfile` fails if the installed `llc-22` is not 22.1.8. `--build-arg LLC_EXPECT=any` skips that check;
then use `--regen-shaders` and read `shaders-regen.txt` before trusting the result.

## Checks (local only, no CI)

`checks.sh <out>/.work/src host` (about 3 min in all) runs everything in the host-c image (limits `VCFG_DOCKER_LIMITS`, default
`--cpus=1.5 --memory=3g --memory-swap=3g`); `run_checks.sh` prints `exit=<code>` after each step. Steps:

1. `elf_arrays.py` and `test_lowmem_valve` / `test_real_traces` (as before).
2. `tools/checks/tidy.sh`: clang-tidy-18 on plugin, classic, launcher and `overlay/vov.c` with the PS4 flags of
   `build_inner.sh` (config `.clang-tidy`). Fails on any diagnostic. About 1 min.
3. `tools/checks/asan.sh`: ASan+UBSan Linux host builds of the pm4scan walkers (`tools/tests/san/pm4_san.c`),
   `profile.c` `prof_copy`, and `tools/tests/test_update_client.py` (Linux path; on Windows the same script builds a
   DLL with `config.json` `llvm_bin`). Fails on any sanitizer report. About 1 min.
4. `tools/checks/fuzz.sh`: libFuzzer harnesses in `tools/fuzz/` (update manifest, update HTTP, ini_kv x2, pm4 walk x2),
   seeds in `tools/fuzz/corpus/`. `VCFG_FUZZ_SECS` seconds per target, default 10 (about 1 min in total).

`VCFG_SKIP_NATIVE=1` skips steps 2 to 4. Each script also runs alone on a worktree, starting its own container:
`tools/checks/tidy.sh <tree>`, `tools/checks/asan.sh <tree> [iterations] [seed]`,
`tools/checks/fuzz.sh <tree> [seconds-per-target] [target...]` (default 60 s per target there).

Fuzz crashes, timeouts and OOM inputs are written to `tools/fuzz/crashes/<target>/` of the tree that was checked (for
`checks.sh` that is the `.work` copy, so copy them out before deleting it). The directory content is git-ignored.
Reproduce with the harness binary and the file, or re-run `fuzz.sh`.
