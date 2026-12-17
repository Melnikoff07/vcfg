<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="docs/img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Frame generation for PS4 games: 30 fps to 60, as a GoldHEN plugin.</b></p>

<div align="center">

**English** ·
[简体中文](docs/i18n/README.zh-CN.md) ·
[हिन्दी](docs/i18n/README.hi.md) ·
[Español](docs/i18n/README.es.md) ·
[العربية](docs/i18n/README.ar.md) ·
[Français](docs/i18n/README.fr.md) ·
[বাংলা](docs/i18n/README.bn.md) ·
[Português (Brasil)](docs/i18n/README.pt-BR.md) ·
[Русский](README_RU.md) ·
[Bahasa Indonesia](docs/i18n/README.id.md)

</div>

<div align="center">

[![Latest release](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![License: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Downloads](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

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

**Current release: [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** For install and update details, read the release notes of the version you install.

## What VCFG does

VCFG adds generated frames to PS4 games. A 30 fps game is shown at 60 Hz.

It is a GoldHEN plugin with an app. The app installs the plugin and sets it up for each game.
You can turn frame generation (FG) on or off for each game.

VCFG is experimental. Some games work well, some show artifacts, and some crash.

## Requirements

- A PS4 console: Base (Phat), Slim or Pro.
- GoldHEN on the console, with plugins enabled (**GoldHEN → Settings → Plugins**).
- A way to install a PKG: the GoldHEN Package Installer.

## Install

1. Download `VCFG_vX.pkg` from [Releases](https://github.com/Melnikoff07/vcfg/releases). Install it with the GoldHEN Package Installer, for example from `/data/pkg`.
2. Enable **GoldHEN → Settings → Plugins**.
3. Start **VCFG** from the home screen. When it starts, the app:
   - copies the plugins to `/data/GoldHEN/plugins/`;
   - backs up `plugins.ini`;
   - adds the supported games to `plugins.ini`. Your other plugins are kept.
4. Pick a game in the app:
   - cross turns FG on or off;
   - triangle opens the settings of the game;
   - square starts the game.
5. Start the game and wait about 20 seconds. Then hold **L3+R3 for 3 seconds** to open the in-game menu.

Games marked **EXPERIMENTAL** are off until you switch them on.

You can change the menu buttons in the app: tab **03 OVERLAY**, **Menu hotkey**. The change takes effect at the next game start.

To remove VCFG, see [Turn off or remove VCFG](#turn-off-or-remove-vcfg).

### What the menu shows

- Options that cannot work with your other settings are hidden, in the menu and in the app. For example, **Below 30 FPS** needs Quality or Sharp.
- Some options show what they do right now: **ACTIVE**, **READY**, **INERT** or **LIMITED**. The header gives the reason for the selected row.
- `probe.log` gets an `options effective:` line at start, at each change and when a state changes.

## New in v2.37

- **Two engines.** The new engine sits next to CLASSIC, the engine from 2.36. `FG PATH` in the app selects AUTO, NEW or CLASSIC for each game.
- **Force FG** keeps generation on in native 60 FPS games: the game runs at 30 and FG makes 60.
- **Recovery after out-of-memory crashes.** The next launch uses a lighter memory mode.
- **Plugin updates from the app.** They are installed only after you confirm. You can restore the previous version.

To update, install **VCFG_v2.37.pkg** from [the release](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37), start VCFG from the home screen, then fully restart the game.
Keep only one VCFG plugin active.

FG stays off for **CUSA10237** and **CUSA19035**. They are not supported at the moment.

The full list of changes and limitations is in the release notes. Older versions: [CHANGELOG.md](CHANGELOG.md).

## Does my game work?

Look at the [compatibility table](docs/COMPATIBILITY_PLAYERS.md). It shows the status and the FPS of each tested game.
The [full compatibility audit](docs/COMPATIBILITY.md) has the details and the known issues.

The result depends on the CUSA ID, the game update, the console model and the output mode.

Your game is not listed? Test it and tell us in Discord or with the [game report form](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## Try the beta

Betas are posted first in [Discord](https://discord.gg/ARjeXpZAk). Join to get early builds and to chat with testers.

Share your result with the [game report form](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
game name or CUSA ID, console, FPS before and after, and any problems.

## Help and community

Ask questions and share test results in [Discord](https://discord.gg/ARjeXpZAk).

## Report a bug

1. In the app, open tab **04 PLUGIN** and press triangle (**DEBUG LOG**) to switch the debug log on.
2. Start the game and make the problem happen again.
3. Go back to the app and press circle (**REPORT**) to save a report. If the app shows a report ID (`ID: #...`), write it down. Also note the **VCFG ID** from the app header.
4. Open the [bug report form](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) and attach `vcfg_report.txt`. It is on your USB stick, or at `/data/vcfg_report.txt` over FTP. If you can, attach `/data/bb_probe/probe.log` too.

> [!IMPORTANT]
> Do not post PSN IDs, account names or IP addresses in issues.

What the report contains:

- the app version, the firmware version and the game versions;
- `plugins.ini`, your settings and the list of plugin files;
- an automatic summary for each game;
- the plugin logs of the last two game starts.

A small flight recorder is always on. It saves the first and last 80 log lines of each game start in `/data/bb_probe/trace-<TITLE>.txt`.
So a report shows where a game start stopped, even when the debug log was off.

## FAQ and troubleshooting

### The game crashes at start

Turn VCFG off for that game: select the game in the app and press cross to switch FG off. Then start the game again.

If it still crashes with FG off, the cause may be another plugin or patch. Keep only one VCFG plugin active.

Keep VCFG off for **CUSA10237** and **CUSA19035**. They are not supported at the moment.

### The in-game menu does not open

Wait about 20 seconds after the game starts. Then hold **L3+R3 for 3 seconds**.

If you changed **Menu hotkey** in the app (tab **03 OVERLAY**), use your own buttons. The change takes effect at the next game start.

### The app shows "NEEDS UPDATE"

The plugin on the console is older than the app. The app installs and updates the plugin when it starts.

To do it again, press cross (**INSTALL**) in **04 PLUGIN**. Then fully restart the game.

### Where are the logs?

- Report: `/data/vcfg_report.txt`, or your USB stick.
- Plugin log: `/data/bb_probe/probe.log`.
- Flight recorder: `/data/bb_probe/trace-<TITLE>.txt`.

These logs stay on the console when you turn off or wipe VCFG in the app.

### Will a 30 fps game run at a steady 60?

VCFG doubles the frame rate of the game. You get a steady 60 only when the game holds a steady 30.
If the game drops to 25, you see about 50. VCFG does not add a variable number of frames to fill up to 60.

### Does it work with 60 fps patches?

Not by default: when a game already runs at 60 fps, VCFG normally does not generate frames.
To use FG anyway, turn on **Force FG** in the in-game menu. The game is then paced to 30 fps and FG generates up to 60. Safety checks can still turn FG off.

### I only want the FPS counter

There is no FPS-counter-only mode yet. It is on our list.

When you switch FG off for a game in the app, VCFG is not loaded for that game, so there is no overlay either.
In a game that works with VCFG, you can switch FG off in the in-game menu (**L3+R3**) and keep the overlay on.

For a simple FPS counter without frame generation, use the one in GoldHEN 2.3 or newer: **Settings → ★ GoldHEN ★ → Game Overlay**. It works without VCFG.

### I see smearing around fast objects

Some smearing at the edges of fast motion is a known limit of generated frames.

Try another mode: Quality, Fast or Sharp. If it is still bad, send a [report](#report-a-bug) and a short video.

### The overlay says FG is on, but the game does not look smoother

Some games stop frame generation after a cutscene or a load, for example when the game sends more work per frame than VCFG can handle.

Send `probe.log` from that session. The log tells us why FG stopped.

### The app keeps VCFG off for my game

Some games use all of the display memory before VCFG loads. Then frame generation cannot start, and the app keeps VCFG off to protect the game.

In the [compatibility table](docs/COMPATIBILITY_PLAYERS.md), these games have the note "FG off (low memory)".

## Turn off or remove VCFG

In the app, open tab **04 PLUGIN**. Press square (**TURN OFF**), or press R2 twice (**WIPE ALL**).

Both buttons remove:

- the VCFG plugin files;
- the VCFG entries in `plugins.ini` and the backups of that file;
- the VCFG settings, adaptation data and profiles.

Both buttons keep the logs in `/data/bb_probe/` and your other plugins.

Do you need a report to share? Save it before you clean.

After you turn VCFG off or on, fully restart the game. The app shows a red **VCFG IS TURNED OFF** banner until you press cross (**INSTALL**) in **04 PLUGIN**.

## For developers

- [Developer guide](docs/DEVELOPMENT.md): how VCFG works, source layout, build, install and test.
- [How to contribute](docs/CONTRIBUTING.md) and [roadmap](docs/ROADMAP.md).
- [Security policy](SECURITY.md): how to report a security problem.

## Disclaimer

VCFG is an independent hobby project. It is not affiliated with, endorsed or sponsored by Sony Interactive Entertainment or any game publisher.

"PS4" is a trademark of its owner. It is used here only to say which hardware the code runs on.
All game titles and trademarks belong to their owners. Games are referred to by their title IDs. No game code or assets are included.
