# VCFG 2.37-beta21

**Beta. Experimental.** This beta turns on new memory and smoothness features for every game at once, so we can see which ones help.

## Important: do not turn FG off if a game crashes

If a game crashes or freezes with this beta, **just restart the game. Do not turn FG off in the menu.**

- On the next start VCFG turns the beta experiments off for that game by itself, and FG keeps working the way it did in 2.37.
- The log shows `BETA EXPERIMENTS OFF after crash #1` in `probe.log`. The experiments stay off for that game until the next VCFG version.
- A freeze counts when the game showed no new frame for 10 seconds before you closed it. A game that stops in its first seconds counts on the second such start in a row, so one quit at the title screen turns nothing off.
- If you turn FG off by hand, we lose the report that tells us which experiment broke the game. Please send a bug report instead (tab **04 PLUGIN**, see the README).

## Memory (mostly PS4 Pro at 1440p / 4K)
- When a game leaves too little video memory, generated frames can use a smaller size (1080p, 900p or 720p) instead of FG stopping with "NO DISPLAY MEM".
- A single 1080p generated frame as a fallback on 1440p and 4K output.
- FG can take memory from the system pool when the game's own pool is full.
- A safer memory release when the game needs its memory back.
- Some memory switches (early_first, gf_ladder, borrow, acq_probe, load_pause) are listed as "on" in the log but are not active yet. They come in the next beta.

## Smoothness and image
- Fewer late frames when the GPU is busy (post_budget, late_tail).
- Fewer broken generated frames on fades and big brightness changes (fade_hi).
- A cadence monitor, and a "NO GPU HEADROOM" hint in the launcher Advisor (CUSA02299).
- GPU-synchronized flips for CUSA06381.
- CUSA01967: safer behaviour when memory runs out.

## FPS counter only
- New launcher option "With FG off: overlay only": the FPS counter with FG off, without touching the game's display memory. Useful for games where FG crashes or breaks the picture. This option needs the beta PKG.

## Tested
- PS4 Pro, Beyond: Two Souls in gameplay: FG on all session, 30 to 60 fps in light scenes, 20 to 40 in heavy scenes, no crashes.
- Base PS4 Slim and PS4 Pro: the self-heal after a crash, a freeze and two early quits.

## Known issues
- PS4 Pro 4K games with no free video memory (CUSA14835, CUSA07823, CUSA08308, CUSA23978) still run without FG.
- Out-of-memory crashes in some Unity games, RDR2 and Ghost of Tsushima are not fixed in this beta.
- Keep only one VCFG plugin. Do not combine it with other frame-rate or scaler plugins.

## Install
- **Auto-update:** open the VCFG launcher and accept "BETA PLUGIN UPDATE AVAILABLE" (CROSS). Then fully restart the game.
- **Go back to 2.37:** launcher tab **06 BETA**, CIRCLE (restore previous version).
