# VCFG for developers

Players: see the [README](../README.md).

VCFG (vibe coded frame generator): optical-flow frame generation for games on PS4 consoles running the
GoldHEN homebrew enabler, as a GoldHEN plugin. The plugin hooks the game's frame
submission, builds a motion field between the previous and the current game frame on the GPU, synthesises an
in-between image and presents it before the real frame: a 30 fps game is shown at 60 Hz.

**Status: experimental.** Compatibility depends on the CUSA ID, game update, console model and output mode.
See [compatibility and known issues](COMPATIBILITY.md) before enabling FG for a title.

## How it works

1. **Observe and admit.** Inspect game buffers, pixel format, command submissions and available DirectMemory before enabling generation.
2. **Generate.** GPU motion estimation and warping synthesize an intermediate image from consecutive game frames. Memory and presentation paths depend on the engine and title profile.
3. **Present.** Quality, Fast and Sharp choose different pacing or sharpening behavior. When a runtime safety gate rejects a frame, it falls back to native presentation.

Details: [ARCHITECTURE.md](ARCHITECTURE.md).

## Layout

| Path | What |
|---|---|
| `launcher/` | the VCFG app (PKG): game cards with console titles and icons, per-game settings, plugin install |
| `plugin/` | new engine (A20/A22 runtime) for CUSA07439: `source/a20_copy_impl.h`, shaders in `shaders/` |
| `classic/` | classic engine (v1.16 line) for the other titles and EXPERIMENTAL games; `classic/build.sh` |
| `overlay/` | in-game menu and FPS counter: CPU renderer (`vov.c`, baked fonts), compositor `osd8.ll`, PC preview |
| `discovery/` | passive plugin: logs how any game presents frames (no GPU commands, no allocations) |
| `tools/` | `console.py` (FTP install / logs with backups), `analyze.py`, `elf_arrays.py`, `compat_table.py` (player compatibility table) |

## Build

Run all commands from the root of the repository. On Linux or macOS, use the [Docker build](../tools/docker-build/README.md).

Requirements: Windows PowerShell, Git Bash, [OpenOrbis toolchain](https://github.com/OpenOrbis/OpenOrbis-PS4-Toolchain),
GoldHEN Plugins SDK, LLVM (clang, ld.lld), Python 3 (Pillow for `overlay/bake_fonts.py`), an LLVM `llc` with the
AMDGPU target for shaders.

```powershell
copy config.example.json config.json                                   # paths and console IP
powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1          # new engine -> build/vcfg/vcfg.prx
powershell -NoProfile -ExecutionPolicy Bypass -File classic/build.ps1  # classic engine -> build/classic/vcfg_classic.prx
powershell -NoProfile -ExecutionPolicy Bypass -File launcher/build_pkg.ps1 -Version 2.37   # -> build/launcher/VCFG_v2.37.pkg
python -I overlay/preview.py build/preview/vov                         # overlay preview PNGs (after building the DLL, see the script)
```

The new engine keeps generated shader arrays in `plugin/source/*.h`; after changing IR in `plugin/shaders`,
regenerate the arrays (`plugin/build_shader.py`) and replace only that shader's block. The classic engine
regenerates `classic/source/shaders.h` on every build.

The player compatibility table `docs/COMPATIBILITY_PLAYERS.md` is generated from `docs/compatibility-evidence.json`.
After you change the evidence file, run `python tools/compat_table.py`.

## Install and test

```powershell
python -I tools/console.py set CUSA07439 build/vcfg/vcfg.prx
python -I tools/console.py logs
```

## Contributing

The most useful contribution right now is a reproducible current-version report with `vcfg_report.txt`.
See [CONTRIBUTING.md](CONTRIBUTING.md), [ROADMAP.md](ROADMAP.md).
Security problems: see [SECURITY.md](../SECURITY.md).

## Rules that keep consoles and saves safe

- Never text-replace inside `shaders.h` / `warp720.h` / `post_cb.h`: regenerate from IR. A global rename once
  corrupted 75 machine words and silently broke motion search.
- Never overwrite a PRX a game may have loaded; always a new file name. No hot unload.
- Never free memory or unregister surfaces before GPU, command and scanout retirement are all proven.
