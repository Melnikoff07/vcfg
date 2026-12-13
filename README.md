<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="docs/img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Frame generation for PS4 games: 30 fps to 60, as a GoldHEN plugin.</b></p>

<p align="center">

[![Latest release](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![License: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Downloads](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</p>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> VCFG is free. There is no official website and no paid version. Do not pay anyone for it.
> VCFG is experimental. Use it at your own risk. Offline, single-player use is recommended.

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="docs/img/compare-1.jpg" width="400" alt="FG off vs FG on, example 1"><br><sub>CUSAxxxxx — FG off / FG on</sub></td>
    <td align="center"><img src="docs/img/compare-2.jpg" width="400" alt="FG off vs FG on, example 2"><br><sub>CUSAxxxxx — FG off / FG on</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/img/compare-3.jpg" width="400" alt="FG off vs FG on, example 3"><br><sub>CUSAxxxxx — FG off / FG on</sub></td>
    <td align="center"><img src="docs/img/compare-4.jpg" width="400" alt="FG off vs FG on, example 4"><br><sub>CUSAxxxxx — FG off / FG on</sub></td>
  </tr>
</table>
-->

**Current release: [v2.36](https://github.com/Melnikoff07/vcfg/releases/tag/v2.36) (1 November 2026).** For install and update details, use the release notes for the PKG you actually installed.

Русское описание: [README_RU.md](README_RU.md).

## What VCFG does

VCFG adds generated frames to PS4 games. A 30 fps game is shown at 60 Hz.
It is a GoldHEN plugin with an app that installs it and sets it up per game.
You can turn frame generation (FG) on or off for each game.
VCFG is experimental. Some games work well, some show artifacts, and some crash.

## Requirements

- A PS4 console: Base (Phat), Slim or Pro.
- GoldHEN on the console, with plugins enabled (**GoldHEN → Settings → Plugins**).
- A way to install a PKG: the GoldHEN Package Installer.

## Install

1. Download `VCFG_vX.pkg` from [Releases](https://github.com/Melnikoff07/vcfg/releases) and install it with the
   GoldHEN Package Installer (e.g. from `/data/pkg`).
2. Enable **GoldHEN → Settings → Plugins**. Start **VCFG** from the home screen. On start it copies the plugins to
   `/data/GoldHEN/plugins/`, backs up `plugins.ini` and maps eligible games (your other plugins are kept).
3. Pick a game (cross toggles FG, triangle opens its settings, square launches it). Other games appear as
   EXPERIMENTAL and are off until you switch them on.
4. Start the game, wait ~20 s, hold **L3+R3 for 3 s** for the in-game menu (the buttons can be changed in the app: OVERLAY tab, "Menu hotkey"; takes effect at the next game start).
   Rows that cannot act under the other settings are hidden (Below 30 FPS needs Quality or Sharp, in the app too). An
   option that can be inert shows what it does now (ACTIVE, READY, INERT or LIMITED) and the header gives the reason of
   the selected row; `probe.log` gets an `options effective:` line at start, at each change and when a state changes.

**Disable / clean reset:** in **04 PLUGIN**, Square (**TURN OFF**) and R2 twice (**WIPE ALL**) both remove
VCFG plugin files, VCFG `plugins.ini` entries/backups, and VCFG settings, adaptation and profiles. They keep logs in
`/data/bb_probe/` and leave third-party plugins alone. A red **VCFG IS TURNED OFF** banner remains until you press
Cross (**INSTALL**) in **04 PLUGIN**. Fully restart the game after changing plugin state. Save a report before cleaning
if you need a single file to share.

## Does my game work?

See which games work, with emoji statuses and FPS: [compatibility table](docs/COMPATIBILITY_PLAYERS.md).
The [full compatibility audit](docs/COMPATIBILITY.md) has the details and the known issues.
Your game is not listed? Test it and tell us in Discord or with the issue form.

## Try the beta

Betas are posted first in [Discord](https://discord.gg/ARjeXpZAk). Join to get early builds and to chat with testers.
Share your result with the [game report form](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
game name / CUSA ID, console, FPS before and after, and any problems.

## Help and community

Ask questions and share test results in [Discord](https://discord.gg/ARjeXpZAk).

## Report a bug

1. In the app, open tab **04 PLUGIN** and press triangle (**debug log on**).
2. Start the game and make the problem occur again.
3. Back in the app, press circle (**save report**). If the app shows a 6-character report ID (VCFG ID), write it down.
4. Open the [bug report form](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml).
   Attach `vcfg_report.txt` (USB stick, or `/data/vcfg_report.txt` over FTP) and, if you can, `/data/bb_probe/probe.log`.

The report holds the app version, `plugins.ini`, firmware and game versions, settings, plugin files, an automatic
summary per game and the plugin logs of the last two game starts. A small flight recorder
(`/data/bb_probe/trace-<TITLE>.txt`: first and last 80 log lines of each game start) is always on, so even a report
saved with the debug log off shows where a game start stopped.

Do not post PSN IDs, account names or IP addresses in issues.

## FAQ and troubleshooting

**The game crashes at start.**
Turn VCFG off for that game: in the app, select the game and press cross to switch FG off. Then start the game again.
If it still crashes with FG off, the cause may be another plugin or patch. Keep only one VCFG plugin active.
Disable VCFG for **CUSA10237**, which is currently unsupported.

**The in-game menu does not open.**
Wait about 20 s after the game starts. Then hold **L3+R3 for 3 s**.
If you changed the menu hotkey in the app (OVERLAY tab, "Menu hotkey"), use your buttons. The change takes effect at the next game start.

**The app shows "NEEDS UPDATE".**
The plugin that is installed on the console is older than the app. The app installs and updates the plugin when it starts.
To do it again, press cross (**INSTALL**) in **04 PLUGIN**. Then fully restart the game.

**Where are the logs?**
The report is `/data/vcfg_report.txt` (or on your USB stick). The plugin log is `/data/bb_probe/probe.log`.
The flight recorder files are `/data/bb_probe/trace-<TITLE>.txt`. A wipe or turn-off in the app keeps these logs.

**Will a 30 fps game run at a steady 60?**
VCFG doubles the frame rate of the game. You get a steady 60 only when the game holds a steady 30.
If the game drops to 25, you see about 50. VCFG does not add a variable number of frames to fill up to 60.

**Does it work with 60 fps patches?**
Not yet. Today, when the game already runs at 60 fps, VCFG does not generate frames. We are working on support for games with 60 fps patches. Follow the progress in Discord.

**I only want the FPS counter.**
There is no FPS-counter-only mode yet. When you switch FG off for a game in the app, the app does not load VCFG for that game, so the overlay does not show either.
In a game that works with VCFG, you can switch FG off in the in-game menu (L3+R3) and keep the overlay on. A separate FPS counter mode is on our list.
For a simple FPS counter without frame generation, use the one in GoldHEN 2.3 or newer: **Settings → ★ GoldHEN ★ → Game Overlay**. It works without VCFG.

**I see smearing around fast objects.**
Some smearing at the edges of fast motion is a known limit of generated frames.
Try another mode (Quality, Fast or Sharp). If it is still bad, send a report and a short video.

**The overlay says FG is on, but the game does not look smoother.**
Some games stop frame generation after a cutscene or a load, for example when the game sends more work per frame than VCFG can handle.
Send `probe.log` from that session. The log tells us why FG stopped.

**The app keeps VCFG off for my game.**
Some games use all of the display memory before VCFG loads. Then frame generation cannot start, and the app keeps VCFG off to protect the game.
In the [compatibility table](docs/COMPATIBILITY_PLAYERS.md), these games have the note "FG off (low memory)".

**How do I remove VCFG?**
In the app, open **04 PLUGIN** and press square (**TURN OFF**) or R2 twice (**WIPE ALL**). See "Disable / clean reset" above.

---

# For developers

VCFG (vibe coded frame generator): optical-flow frame generation for games on PS4 consoles running the
GoldHEN homebrew enabler, as a GoldHEN plugin. The plugin hooks the game's frame
submission, builds a motion field between the previous and the current game frame on the GPU, synthesises an
in-between image and presents it before the real frame: a 30 fps game is shown at 60 Hz.

**Status: experimental.** Compatibility depends on the CUSA ID, game update, console model and output mode.
See [compatibility and known issues](docs/COMPATIBILITY.md) before enabling FG for a title.

## New in v2.36

- **Quality** keeps the existing quality path. **Fast** reduces the present queue and uses timer pacing for lower latency; **Sharp** applies stronger sharpening to the real frame before generation.
- Reduced repeating-texture shimmer and thin-object flicker, improved contour and screen-edge warping, and support for 3200×1800 and non-16:9 frames in the warp pass.
- Audio, memory and crash fixes for multiple CUSA families; menus show effective option states (ACTIVE / READY / INERT / LIMITED).
- Linux/macOS builds via [Docker](tools/docker-build/README.md).

Install **VCFG_v2.36.pkg** from [the release](https://github.com/Melnikoff07/vcfg/releases/tag/v2.36).
Existing `config-<TITLE>.ini` settings remain valid; per-title `adapt-*` data resets on first run.
Keep only one VCFG plugin active. Disable VCFG for **CUSA10237**, which is currently unsupported.
See the release notes for the full change list and limitations. Older versions: [CHANGELOG.md](CHANGELOG.md).

*Independent hobby project. Not affiliated with, endorsed or sponsored by Sony Interactive Entertainment or any game
publisher. "PS4" is a trademark of its owner and is used here only to say which hardware the code runs on. Games are
referred to by their title IDs. No game code or assets are included.*

## How it works

1. **Observe and admit.** Inspect game buffers, pixel format, command submissions and available DirectMemory before enabling generation.
2. **Generate.** GPU motion estimation and warping synthesize an intermediate image from consecutive game frames. Memory and presentation paths depend on the engine and title profile.
3. **Present.** Quality, Fast and Sharp choose different pacing or sharpening behavior. When a runtime safety gate rejects a frame, it falls back to native presentation.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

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

Requirements: Windows PowerShell, Git Bash, [OpenOrbis toolchain](https://github.com/OpenOrbis/OpenOrbis-PS4-Toolchain),
GoldHEN Plugins SDK, LLVM (clang, ld.lld), Python 3 (Pillow for `overlay/bake_fonts.py`), an LLVM `llc` with the
AMDGPU target for shaders.

```powershell
copy config.example.json config.json                                   # paths and console IP
powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1          # new engine -> build/vcfg/vcfg.prx
powershell -NoProfile -ExecutionPolicy Bypass -File classic/build.ps1  # classic engine -> build/classic/vcfg_classic.prx
powershell -NoProfile -ExecutionPolicy Bypass -File launcher/build_pkg.ps1 -Version 2.36   # -> build/launcher/VCFG_v2.36.pkg
python -I overlay/preview.py build/preview/vov                         # overlay preview PNGs (after building the DLL, see the script)
```

The new engine keeps generated shader arrays in `plugin/source/*.h`; after changing IR in `plugin/shaders`,
regenerate the arrays (`plugin/build_shader.py`) and replace only that shader's block. The classic engine
regenerates `classic/source/shaders.h` on every build.

The player compatibility table `docs/COMPATIBILITY_PLAYERS.md` is generated from `docs/compatibility-evidence.json`.
After you change the evidence file, run `python tools/compat_table.py`.

## Install and test (developers)

```powershell
python -I tools/console.py set CUSA07439 build/vcfg/vcfg.prx
python -I tools/console.py logs
```

## Contributing

The most useful contribution right now is a reproducible current-version report with `vcfg_report.txt`.
See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md), [docs/ROADMAP.md](docs/ROADMAP.md).
Security problems: see [SECURITY.md](SECURITY.md).

## Rules that keep consoles and saves safe

- Never text-replace inside `shaders.h` / `warp720.h` / `post_cb.h`: regenerate from IR. A global rename once
  corrupted 75 machine words and silently broke motion search.
- Never overwrite a PRX a game may have loaded; always a new file name. No hot unload.
- Never free memory or unregister surfaces before GPU, command and scanout retirement are all proven.

---

All game titles and trademarks belong to their owners. VCFG is not affiliated with or endorsed by Sony Interactive Entertainment or any publisher.
