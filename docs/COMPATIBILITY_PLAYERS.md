<!-- Generated file. Do not edit by hand. -->
<!-- Regenerate: python tools/compat_table.py -->

# Game compatibility

**39 works / 30 with issues / 17 crash / 76 need testing / 1 not supported** (163 games)

**Not listed or wrong? Report it with the [game report form](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml) or in [Discord](https://discord.gg/ARjeXpZAk).**

This page lists the games with log reports, by CUSA ID. It combines the v2.36 audit ([compatibility evidence](compatibility-evidence.json)) and later reports, including 2.37 beta builds ([update](compatibility-evidence-update.json)). For each console the newest VCFG version wins.
For the full audit and the known limits, read [COMPATIBILITY.md](COMPATIBILITY.md).
A game that is not listed has no report. This does not mean that it fails.

This file is generated. To update it, run `python tools/compat_table.py`.

## What the symbols mean

- ✅ **Works**: Frame generation ran for 2 minutes or more and no crash was logged. This does not guarantee picture quality, audio or a full playthrough.
- ⚠️ **Works with issues**: Frame generation ran, but other reports show a crash, a stop or a problem. Settings and game versions can differ between reports.
- 💥 **Crashes**: A crash was logged and no working session was seen. The crash is not proven to come from VCFG.
- ❓ **Needs testing**: The reports are too short or too few to say if it works. Frame generation may also have been off.
- ⛔ **Not supported**: Known problem in this release. Turn VCFG off for this game.
- **-**: No report from this console model.

Each result is for the exact CUSA ID only, not for other regions of the same game.
If the logs do not show the console model, the result is shown in both console columns.
FPS is the game frame rate before and the output frame rate with frame generation, from the logs. "-" means not measured.

## Games

| Game | CUSA | Base/Slim | Pro | FPS (before -> after) | Last tested | Notes |
|---|---|---|---|---|---|---|
| Alien: Isolation | CUSA00362 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-09) | - |
| Assassin's Creed Freedom Cry | CUSA00416 | ✅ Works | - | 30 -> 59 | 2.36 (2026-12-13) | - |
| Assassin's Creed Mirage | CUSA33151 | ✅ Works | ✅ Works | 30 -> 60 | 2.36 (2026-12-13) | - |
| Assassin's Creed Odyssey | CUSA09303 | ✅ Works | - | 26 -> 52 | 2.36 (2026-12-12) | - |
| Assassin's Creed Syndicate | CUSA02389 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-06) | - |
| Bloodborne | CUSA03173 | ✅ Works | ✅ Works | 30 -> 60 | 2.37-beta19 (2026-12-12) | - |
| Dark Souls III | CUSA03388 | ✅ Works | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-13) | Pro: no FG output seen |
| Days Gone | CUSA09176 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-06) | - |
| Driveclub | CUSA00093 | ✅ Works | - | - | 2.37-beta19 (2026-12-10) | - |
| EA Sports UFC 4 | CUSA14204 | ✅ Works | - | - | 2.36 (2026-12-12) | - |
| Far Cry 3 Classic Edition | CUSA10326 | - | ✅ Works | - | 2.36 (2026-11-02) | - |
| Farm Together | CUSA13483 | - | ✅ Works | - | 2.36 (2026-12-13) | - |
| Fatal Frame: Mask of the Lunar Eclipse | CUSA36876 | - | ✅ Works | 30 -> 60 | 2.37-beta19 (2026-12-13) | - |
| FIFA 14 | CUSA00128 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| God of War | CUSA07408 | ✅ Works | ✅ Works | 28 -> 49 | 2.37-beta14 (2026-11-29) | - |
| God of War | CUSA07410 | ✅ Works | - | 29 -> 57 | 2.37-beta19 (2026-12-10) | - |
| God of War Ragnarök | CUSA34384 | ✅ Works | - | 30 -> 60 | 2.37-beta19 (2026-12-12) | - |
| God of War Ragnarök | CUSA34386 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| Grand Theft Auto V | CUSA00419 | ✅ Works | ✅ Works | 30 -> 60 | 2.37-beta19 (2026-12-12) | - |
| Mad Max | CUSA02703 | ✅ Works | - | - | 2.37-beta19 (2026-12-13) | - |
| Maid of Sker | CUSA14893 | ✅ Works | - | 20 -> 36 | 2.37-beta19 (2026-12-10) | - |
| Metal Gear Solid V: The Definitive Experience | CUSA05597 | ✅ Works | - | 30 -> 60 | 2.37-beta19 (2026-12-12) | - |
| Middle-earth: Shadow of Mordor - Game of the Year Edition | CUSA02152 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-09) | - |
| Minecraft | CUSA00744 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| Mortal Kombat 11 | CUSA11379 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-13) | - |
| Naruto Shippuden: Ultimate Ninja Storm 4 | CUSA02412 | ✅ Works | - | - | 2.37-beta16 (2026-12-07) | - |
| Naruto Shippuden: Ultimate Ninja Storm 4 Road to Boruto | CUSA06381 | ✅ Works | - | - | 2.37-beta16 (2026-12-06) | - |
| Naruto Shippuden: Ultimate Ninja Storm Trilogy | CUSA06417 | ✅ Works | - | - | 2.37-beta16 (2026-12-06) | - |
| Need for Speed Hot Pursuit Remastered | CUSA23265 | - | ✅ Works | 29 -> 59 | 2.36 (2026-12-13) | - |
| Ratchet & Clank | CUSA01073 | ✅ Works | - | 29 -> 41 | 2.36 (2026-12-13) | - |
| Resident Evil 2 | CUSA09171 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-13) | - |
| Shadow of the Colossus | CUSA08809 | ✅ Works | - | 28 -> 56 | 2.36 (2026-12-12) | - |
| Sleeping Dogs: Definitive Edition | CUSA01004 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-13) | - |
| Tekken 7 | CUSA06014 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-09) | - |
| The Witcher 3: Wild Hunt - Game of the Year Edition | CUSA05573 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| Tom Clancy's Ghost Recon Wildlands | CUSA02902 | ✅ Works | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-12) | Pro: no FG output seen |
| Uncharted 4: A Thief's End | CUSA00341 | ✅ Works | ❓ Needs testing | 30 -> 60 | 2.37-beta19 (2026-12-09) | Pro: no FG output seen |
| Uncharted: The Nathan Drake Collection | CUSA02344 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| World War Z Aftermath | CUSA14046 | ✅ Works | - | 30 -> 60 | 2.36 (2026-12-12) | - |
| A Plague Tale: Innocence | CUSA10812 | ⚠️ Works with issues | - | - | 2.37-beta19 (2026-12-09) | FG off |
| Bloodborne | CUSA00900 | ⚠️ Works with issues | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-13) | Base/Slim: crash, FG off; Pro: FG off (low memory) |
| Call of Duty: Black Ops III | CUSA03004 | ⚠️ Works with issues | - | 29 -> 59 | 2.36 (2026-12-12) | crash |
| Call of Duty: Ghosts | CUSA00018 | 💥 Crashes | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-06) | Base/Slim: crash; Pro: short FG run only |
| CarX Drift Racing Online | CUSA15633 | ⚠️ Works with issues | - | - | 2.36 (2026-11-02) | FG off |
| Cyberpunk 2077 | CUSA16596 | ✅ Works | ⚠️ Works with issues | 20 -> 40 | 2.37-beta19 (2026-12-09) | Pro: FG off (resolution not supported) |
| Death Stranding | CUSA11260 | ⚠️ Works with issues | - | 28 -> 56 | 2.36 (2026-12-13) | crash, FG off (low memory) |
| Final Fantasy XII The Zodiac Age | CUSA05532 | ⚠️ Works with issues | - | - | 2.37-beta19 (2026-12-11) | crash on boot |
| Ghost of Tsushima | CUSA11456 | ✅ Works | ❓ Needs testing | - | 2.37-beta18 (2026-12-08) | Pro: FG off (resolution not supported) |
| Ghost of Tsushima | CUSA13323 | ⚠️ Works with issues | ❓ Needs testing | - | 2.37-beta19 (2026-12-12) | Base/Slim: FG off (low memory); Pro: FG off (resolution not supported) |
| Grand Theft Auto V | CUSA00411 | 💥 Crashes | ✅ Works | 30 -> 60 | 2.37-beta19 (2026-12-10) | Base/Slim: crash |
| Horizon Forbidden West | CUSA28561 | ⚠️ Works with issues | ⚠️ Works with issues | - | 2.36 (2026-11-02) | crash |
| Horizon Zero Dawn | CUSA07319 | ⚠️ Works with issues | - | - | 2.36 (2026-12-13) | crash |
| Killzone Shadow Fall | CUSA00191 | ⚠️ Works with issues | - | - | 2.36 (2026-11-02) | crash |
| Marvel's Spider-Man | CUSA02299 | ⚠️ Works with issues | - | 30 -> 43 | 2.37-beta19 (2026-12-10) | FG off (safe mode) |
| Pinball FX3 | CUSA04907 | - | ⚠️ Works with issues | 30 -> 60 | 2.36 (2026-12-13) | crash |
| Prodeus | CUSA31340 | 💥 Crashes | ❓ Needs testing | - | 2.36 (2026-12-13) | Base/Slim: crash; Pro: short FG run only |
| Rage 2 | CUSA10300 | ⚠️ Works with issues | - | 30 -> 60 | 2.37-beta19 (2026-12-12) | FG off (safe mode) |
| Red Dead Redemption | CUSA36843 | ⚠️ Works with issues | - | 30 -> 60 | 2.36 (2026-12-13) | crash, FG off (low memory) |
| Red Dead Redemption 2 | CUSA03041 | ✅ Works | ⚠️ Works with issues | 24 -> 47 | 2.36 (2026-12-13) | Pro: FG off |
| Red Dead Redemption 2 | CUSA08519 | ⚠️ Works with issues | ❓ Needs testing | - | 2.37-beta19 (2026-12-09) | Base/Slim: crash on boot; Pro: no FG output seen |
| Resident Evil 4 | CUSA33388 | ⚠️ Works with issues | ❓ Needs testing | 29 -> 59 | 2.37-beta19 (2026-12-09) | Base/Slim: crash; Pro: FG off (safe mode) |
| Rollerdrome | CUSA34254 | ⚠️ Works with issues | ❓ Needs testing | - | 2.36 (2026-12-06) | Base/Slim: crash; Pro: short FG run only |
| Sekiro: Shadows Die Twice | CUSA13801 | ✅ Works | ❓ Needs testing | 30 -> 60 | 2.37-beta18 (2026-12-08) | Pro: FG off (resolution not supported) |
| Serious Sam Collection | CUSA08218 | - | ⚠️ Works with issues | - | 2.37-beta19 (2026-12-13) | crash, FG off (resolution not supported) |
| The Last of Us Remastered | CUSA00552 | ⚠️ Works with issues | - | - | 2.37-beta16 (2026-12-06) | FG off |
| The Last of Us Remastered | CUSA00556 | ❓ Needs testing | ✅ Works | 30 -> 60 | 2.37-beta14 (2026-11-28) | Base/Slim: FG off (safe mode) |
| Uncharted: The Lost Legacy | CUSA07875 | ⚠️ Works with issues | - | - | 2.36 (2026-11-02) | crash |
| Until Dawn | CUSA00359 | ⚠️ Works with issues | - | - | 2.36 (2026-11-02) | crash |
| YouTube | CUSA01015 | ⚠️ Works with issues | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-13) | Base/Slim: FG off (low memory); Pro: no FG output seen |
| Atomic Heart | CUSA37321 | 💥 Crashes | 💥 Crashes | - | 2.37-beta16 (2026-12-06) | crash, FG off (low memory) |
| Days Gone | CUSA09175 | ❓ Needs testing | 💥 Crashes | - | 2.36 (2026-12-13) | Base/Slim: FG off (safe mode gave up); Pro: crash |
| EA Sports UFC 3 | CUSA06536 | 💥 Crashes | - | - | 2.36 (2026-12-12) | crash, FG off |
| eFootball PES 2021 Season Update | CUSA18676 | 💥 Crashes | - | - | 2.36 (2026-11-02) | crash |
| eFootball PES 2021 Season Update | CUSA18740 | 💥 Crashes | 💥 Crashes | - | 2.36 (2026-12-13) | Base/Slim: crash, FG off (low memory); Pro: crash |
| Elden Ring | CUSA18723 | ❓ Needs testing | 💥 Crashes | - | 2.37-beta19 (2026-12-12) | Base/Slim: FG off (low memory); Pro: crash, FG off (safe mode gave up) |
| Five Nights at Freddy's: Security Breach | CUSA29533 | 💥 Crashes | - | - | 2.37-beta14 (2026-11-28) | crash, FG off |
| Ghost of Tsushima | CUSA32709 | 💥 Crashes | - | - | 2.36 (2026-12-12) | crash |
| Grand Theft Auto III - The Definitive Edition | CUSA26613 | - | 💥 Crashes | - | 2.36 (2026-12-06) | crash |
| Horizon Zero Dawn: Complete Edition | CUSA10212 | - | 💥 Crashes | - | 2.36 (2026-11-02) | crash |
| Horizon Zero Dawn: Complete Edition | CUSA10213 | 💥 Crashes | 💥 Crashes | - | 2.36 (2026-12-13) | crash |
| Resident Evil 4 | CUSA33387 | 💥 Crashes | - | - | 2.36 (2026-11-02) | crash |
| S.T.A.L.K.E.R.: Shadow of Chornobyl | CUSA43932 | 💥 Crashes | - | - | 2.36 (2026-11-02) | crash |
| Stranger of Paradise Final Fantasy Origin | CUSA29578 | 💥 Crashes | - | - | 2.36 (2026-12-13) | crash |
| The Last of Us Part II | CUSA07820 | 💥 Crashes | 💥 Crashes | - | 2.37-beta19 (2026-12-13) | Base/Slim: crash on boot; Pro: crash, FG off (safe mode) |
| WWE 2K15 | CUSA00781 | 💥 Crashes | - | - | 2.36 (2026-12-09) | crash |
| - | CUSA22062 | 💥 Crashes | - | - | 2.36 (2026-12-13) | crash |
| A Way Out | CUSA08004 | ❓ Needs testing | - | - | 2.37-beta14 (2026-11-28) | FG off (safe mode) |
| Amnesia: The Bunker | CUSA40994 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-10) | no FG output seen |
| Assassin's Creed Freedom Cry | CUSA00435 | ❓ Needs testing | - | - | 2.37-beta19 | FG off (safe mode) |
| Assassin's Creed III Remastered | CUSA11560 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | Base/Slim: short FG run only; Pro: no FG output seen |
| Assassin's Creed IV Black Flag | CUSA00010 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-06) | FG off (resolution not supported) |
| Beyond: Two Souls | CUSA00512 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | Base/Slim: no FG output seen; Pro: short FG run only |
| Borderlands 3 | CUSA07823 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | FG off (HDR on) |
| Call of Duty: Modern Warfare 2 Campaign Remastered | CUSA09249 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | FG off |
| Charon's Staircase | CUSA32328 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-10) | FG off (safe mode) |
| Contra: Operation Galuga | CUSA42378 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-12) | Base/Slim: short FG run only; Pro: no FG output seen |
| Control | CUSA11454 | - | ❓ Needs testing | - | 2.37-beta18 (2026-12-08) | FG off (resolution not supported) |
| Convergence: A League of Legends Story | CUSA31695 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | short FG run only |
| Cyberpunk 2077 | CUSA16579 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-07) | short FG run only |
| Dave the Diver | CUSA45599 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-09) | short FG run only |
| Dead Cells | CUSA11253 | ❓ Needs testing | - | - | 2.36 (2026-12-13) | FG off (buffer setup failed) |
| Disco Elysium | CUSA26506 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | short FG run only |
| Dishonored: Death of the Outsider | CUSA08779 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-03) | FG off (safe mode) |
| Doom | CUSA02092 | ❓ Needs testing | - | - | 2.36 (2026-12-13) | short FG run only |
| Dragon Ball Z: Kakarot | CUSA14655 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-09) | Base/Slim: FG off (low memory); Pro: FG off |
| Dredge | CUSA35761 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | short FG run only |
| Dying Light 2: Stay Human | CUSA12555 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-13) | FG off (low memory) |
| Dying Light: The Following - Enhanced Edition | CUSA03946 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-12) | FG off (low memory) |
| EA Sports FC 27 | CUSA57220 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-04) | FG off (HDR on) |
| EA Sports UFC 3 | CUSA06534 | ❓ Needs testing | ❓ Needs testing | 30 -> 60 | 2.37-beta19 | Base/Slim: short FG run only; Pro: no FG output seen |
| eFootball PES 2020 | CUSA14927 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-10) | FG off (safe mode) |
| Elden Ring | CUSA28863 | - | ❓ Needs testing | - | 2.36 (2026-11-02) | FG off |
| F1 24 | CUSA44372 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | FG off |
| Far Cry 4 | CUSA00462 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-11) | FG off (low memory) |
| FIFA 17 | CUSA03214 | ❓ Needs testing | - | - | 2.36 (2026-12-12) | short FG run only |
| FIFA 17 | CUSA03275 | ❓ Needs testing | - | - | 2.36 (2026-12-13) | short FG run only |
| Final Fantasy VII Remake | CUSA07211 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-11) | FG off (low memory) |
| Gang Beasts | CUSA04865 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | short FG run only |
| God of War | CUSA07412 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | Base/Slim: FG off (safe mode); Pro: no FG output seen |
| God of War: Sons of Sparta | CUSA57767 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-04) | FG off (safe mode) |
| Grand Theft Auto: San Andreas - The Definitive Edition | CUSA26619 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | FG off |
| Green Hell | CUSA26347 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | short FG run only |
| Hogwarts Legacy | CUSA12771 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | FG off |
| Hollow Knight | CUSA13285 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-12) | short FG run only |
| Hollow Knight: Silksong | CUSA39420 | ❓ Needs testing | - | - | 2.36 (2026-12-12) | short FG run only |
| Horizon Forbidden West | CUSA24705 | ❓ Needs testing | ❓ Needs testing | 30 -> 60 | 2.36 (2026-12-06) | short FG run only |
| Horizon Zero Dawn | CUSA01967 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta18 (2026-12-08) | FG off (safe mode) |
| House Flipper | CUSA23090 | - | ❓ Needs testing | - | 2.36 (2026-12-13) | FG off (buffer setup failed) |
| inFAMOUS Second Son | CUSA00004 | ❓ Needs testing | - | - | 2.36 (2026-12-13) | FG off (low memory) |
| Jak II | CUSA07990 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-11-02) | no FG output seen |
| Lake | CUSA31991 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-06) | short FG run only |
| Life is Strange Remastered | CUSA23978 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | FG off (safe mode) |
| Mafia: Definitive Edition | CUSA18097 | - | ❓ Needs testing | - | 2.36 (2026-11-02) | FG off |
| Marvel's Spider-Man | CUSA11995 | - | ❓ Needs testing | - | 2.36 (2026-11-02) | no FG output seen |
| Marvel's Spider-Man: Miles Morales | CUSA17722 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-12) | FG off (low memory) |
| Marvel's Spider-Man: Miles Morales | CUSA17776 | ❓ Needs testing | - | - | 2.37-beta14 (2026-11-28) | FG off (low memory) |
| Mass Effect Legendary Edition | CUSA19515 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-12) | short FG run only |
| Max Payne | CUSA04488 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-11-02) | no FG output seen |
| Metal Gear Solid V: The Phantom Pain | CUSA01154 | - | ❓ Needs testing | - | 2.37-beta19 (2026-12-10) | FG off (safe mode) |
| Minecraft | CUSA00265 | ❓ Needs testing | ❓ Needs testing | - | 2.37-beta16 (2026-12-06) | FG off (safe mode) |
| Naruto x Boruto Ultimate Ninja Storm Connections | CUSA32836 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | no FG output seen |
| Need for Speed Heat | CUSA15081 | ❓ Needs testing | - | - | 2.37-beta16 (2026-12-01) | FG off (HDR on) |
| No Man's Sky | CUSA03952 | ❓ Needs testing | - | - | 2.37-beta18 (2026-12-08) | FG off (low memory) |
| Pac-Man World 2 Re-Pac | CUSA44878 | - | ❓ Needs testing | - | 2.36 (2026-11-02) | FG off |
| Paint the Town Red | CUSA28430 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | short FG run only |
| Persona 5 Royal | CUSA17416 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | Base/Slim: FG off (low memory); Pro: FG off |
| Prince of Persia: The Lost Crown | CUSA36582 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | short FG run only |
| Project CARS 2 | CUSA06569 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-10) | FG off (buffer format not supported) |
| Sonic Racing: CrossWorlds | CUSA35016 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-11) | FG off (low memory) |
| Terminator 2D: No Fate | CUSA51101 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-09) | short FG run only |
| The Crew 2 | CUSA09665 | ❓ Needs testing | - | 30 -> 56 | 2.37-beta16 (2026-12-03) | short FG run only |
| The Last of Us Part II | CUSA10249 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-12) | FG off (HDR on) |
| The Mortuary Assistant | CUSA43772 | ❓ Needs testing | - | - | 2.36 (2026-11-02) | short FG run only |
| Tomb Raider: Definitive Edition | CUSA00107 | ❓ Needs testing | - | - | 2.36 (2026-12-06) | no FG output seen |
| Truck & Logistics Simulator | CUSA39369 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-06) | no FG output seen |
| Uncharted 4: A Thief's End | CUSA00917 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-13) | Base/Slim: short FG run only; Pro: no FG output seen |
| Uncharted: The Nathan Drake Collection | CUSA02320 | ❓ Needs testing | - | 30 -> 60 | 2.36 (2026-12-12) | short FG run only |
| Unknown 9: Awakening | CUSA34016 | - | ❓ Needs testing | - | 2.36 (2026-11-02) | FG off |
| Visage | CUSA20594 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-11) | FG off (low memory) |
| What Remains of Edith Finch | CUSA06886 | ❓ Needs testing | - | - | 2.37-beta19 (2026-12-11) | FG off (safe mode) |
| WRC Generations - The FIA WRC Official Game | CUSA33609 | ❓ Needs testing | - | - | 2.36 (2026-12-12) | short FG run only |
| WWE 2K25 | CUSA48576 | ❓ Needs testing | ❓ Needs testing | - | 2.36 (2026-12-06) | no FG output seen |
| Horizon Zero Dawn: Complete Edition | CUSA10237 | ⛔ Not supported | - | - | 2.36 (2026-11-02) | known problem, turn VCFG off |
