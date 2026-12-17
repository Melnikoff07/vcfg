# VCFG session summary, format v1

Source: issue #10 (draft proposal). Status: draft. Open questions are listed at the end and still need the owner's answers.

One JSON object per game launch, one file per launch.

## Flow

1. The plugin (classic and Pro) writes `/data/bb_probe/sessions/session-<boot>.json`.
   - It rewrites the whole file every 30 s and once more at `plugin_unload`.
   - It writes to `session-<boot>.json.tmp` first, then renames it, so a power cut never leaves a half-written file.
   - It keeps at most 200 files and deletes the oldest by mtime.
   - It writes no file when the title id is not a `CUSAnnnnn` id (for example `UNKNOWN`).
   - The final write (`exit` or `crash`) waits up to 100 ms for a periodic write in progress, then writes again,
     so a late `running` file cannot replace the final one.
2. When the launcher starts, it sends each file to `POST /api/v1/report` with the header `X-VCFG-Kind: session`.
   - The body is the raw JSON.
   - The launcher deletes the file after a 2xx answer.
   - It also deletes an empty or oversize file, and a file the server refuses with 400 or 413 (it can never be accepted).
   - It keeps the file on any other non-2xx answer, and stops sending after 3 such answers in one start.
   - It stops on a network error and keeps the file.
   - It sends only when `auto_send=1`, and never at privacy level L2, the same rule as crash auto-send.
   - It sends at most 50 files per start.
   - The whole upload has a time budget of 5 s, because it runs before `video_init` (on a black screen). The launcher
     checks the budget before each file, and the same limit cuts the connect, send and read waits of the POST in
     progress. When the budget runs out, it stops and keeps the remaining files for the next start.
   - It skips the session that is still live, where `end` is `"running"` and mtime is under 60 s old.
3. The server accepts only the keys listed below.
   - It drops unknown keys and logs a count of them.
   - It drops an optional key whose value has a wrong type, length or format, stores the rest of the session, and
     logs the count and the key names. Unknown and invalid keys together go to `sessions.dropped_keys`.
   - It rejects a body over 8 KB, invalid JSON, or a wrong type, length or format in a required key (`v`, `cusa`,
     `console_id`, `boot`, `end`) with 400.
   - It answers 503 to sessions when the DB cannot be opened at server start (logged once). Crash and manual reports
     are still saved as files.
   - It stores no sender IP.
   - It limits the rate per `console_id` (120 sessions per hour) and for all consoles together (3000 per hour),
     and answers 429 above that. The limiter tracks at most 10000 console ids at once.
   - It answers 503 when DB + WAL is over 2 GB or the DB disk has under 1 GB free (both configurable).
   - It drops a connection that stalls for 20 s on a read or write, and serves at most 64 connections at once.

## Keys

All keys are optional except `v`, `cusa`, `console_id`, `boot` and `end`. Missing means unknown.

### Who
| key | type | notes |
|---|---|---|
| `v` | int | format version = 1 |
| `cusa` | str | `^CUSA\d{5}$` |
| `app_ver` | str | `^[0-9A-Za-z._?-]{1,16}$`, e.g. `01.05` |
| `vcfg_ver` | str | `2.37`, `2.37.1`, `2.37-beta21` (`-alpha`/`-beta`/`-rc` + number) or `dev`, from `vcfg_build.h` |
| `engine` | str | `classic` or `pro` |
| `fw` | str | `^\d{1,3}\.\d{2}$`, e.g. `9.00` |
| `neo` | bool | true on a PS4 Pro |
| `console_id` | str | `^[0-9a-f]{8,16}$`, the launcher's anonymous id from `/data/vcfg_cid` (8 hex). The plugin only reads it (first 8 hex chars, lowercased) and never rewrites a valid file. It creates the file in the launcher's format (`%08x` + newline) only when it is missing or broken |
| `boot` | str | `^[0-9a-f]{16}$`, a random nonce per launch; also the file name |
| `start_ts` | int | unix seconds at plugin load, 1500000000..4000000000. Absent when the console clock is not plausible |

### Screen
| key | type | notes |
|---|---|---|
| `w`, `h` | int | from the `attr:` line |
| `fmt` | str | `^0x[0-9a-f]{8}$` |
| `hdr` | bool | |

### Settings
| key | type | notes |
|---|---|---|
| `fg` | int | 0/1 |
| `mode` | int | |
| `preset` | str | `quality`, `fast` or `sharp` |
| `sharp`, `enhance`, `overlay`, `fps_lock`, `below30`, `shallow_queue` | int | |
| `fg_path` | str | `AUTO`, `NEW` or `CLASSIC` |
| `inert` | str | ≤ 64 chars, why an option has no effect |

### AUTO recipe
| key | type | notes |
|---|---|---|
| `two_buffer`, `shave`, `reg`, `pace` | int | |
| `ladder` | int | current `LADDER` step |

### Run
| key | type | notes |
|---|---|---|
| `secs` | int | seconds since plugin load |
| `first_frame_s` | float | absent if no frame was presented |
| `fg_state` | str | `on`, `off` or `hold` |
| `fg_reason` | str | ≤ 32 chars, e.g. `NO MBUF`, `INERT ...` |
| `apply_reason` | str | `^[A-Z0-9_]{1,32}$`, a token: why FG or the engine is not applied as set. See "Apply reasons" |
| `rate_changes` | int | |

### FPS
| key | type | notes |
|---|---|---|
| `native_fps_avg`, `native_fps_min`, `native_fps_max` | float | game frames per second |
| `output_fps_avg` | float | native plus generated frames shown per second |
| `le35`, `mid`, `ge48` | int | seconds in each band |
| `fg_hits`, `fg_frames` | int | raw counters `g_st_fg_hits` / `g_st_fg_frames` |

### Memory and boot
| key | type | notes |
|---|---|---|
| `dm_tot`, `dm_free` | int | MiB at start, from `PRODIAG boot:` |
| `boot_stage` | str | ≤ 32 chars, last stage reached in `boot-CUSA.txt` |

### End
| key | type | notes |
|---|---|---|
| `end` | str | `running` (periodic write), `exit` (plugin_unload), `crash` (crash handler) |
| `sig`, `code` | int | crash only |
| `thread` | str | ≤ 32 chars, crash only |
| `module`, `off` | str | `^[A-Za-z0-9_.-]{1,40}(\[seg\d\]|\[\d{1,3}\])?$` (`eboot.bin`, `libSceGnmDriver.sprx[seg1]`, `flex_vmap[12]`) / `^0x[0-9a-fA-F]{1,16}$`, crash only |
| `t_crash` | int | seconds, crash only |
| `game_oom` | bool | crash only |

On the server, a session whose last stored `end` is `running` counts as `unknown`.

### Apply reasons

`apply_reason` holds one token. The engine checks its rules in the order below and sends the first one that holds.
When none holds, it sends the launcher's token (the second list). When there is no token at all, the key is absent.

From the engine (classic checks every rule; Pro checks the crash guard, the unsupported title and the inert text):

| token | when |
|---|---|
| `UNSUPPORTED_TITLE` | the title is not a known game, and FG is off because of it |
| `CRASH_GUARD_FG_OFF` | the crash counter turned FG off (classic: 2 early crashes in `adapt-<CUSA>.ini`; Pro: `SAFE MODE (CRASH #n)`) |
| `SAFE_GIVEN_UP` | classic safe state 2: VCFG never touches the game |
| `PRO_CLASSIC_STRIKE` | classic on a PS4 Pro: classic 2.36 failed on this title before, FG off |
| `RES_REJECT_<W>X<H>` | no FG for this output size, e.g. `RES_REJECT_3360X1890` (#84). `RES_REJECT` when the size is unknown |
| `PRO_RES_TO_CLASSIC` | classic on a PS4 Pro: the new mode cannot take this size, the start went to classic 2.36 |
| `FG_PIN_CLASSIC` | classic on a PS4 Pro: `fg_path` NEW was asked, the title is pinned to classic 2.36 |
| `FG_BASE_CLASSIC` | classic on a base PS4, FG running: `fg_path` AUTO, the title starts classic 2.36 by default (CUSA18723, CUSA08519 and CUSA17419 families, CUSA16490, CUSA16596); a not-running reason wins |
| `NO_MBUF` | FG is not running: `INERT: NO MBUF (n)` |
| `LOWMEM` | FG is not running: an inert text with `LOWMEM` (e.g. `INERT: SAFE CANVAS LOWMEM`) |
| other | FG is not running: the inert text without `INERT: ` and `SAFE `, in upper case, other characters as `_` (e.g. `NO_DISPLAY_MEM`, `CANVAS_FORMAT`) |

From the launcher. At start, after an update and after a rollback, the launcher writes one token to
`/data/bb_probe/plugin_reason` and logs it (`plugin_reason=...` in the app log). The plugins read the file at load.
A start that changes nothing removes the file.

| token | when |
|---|---|
| `PLUGIN_INSTALL` | no plugins were installed; the package's are installed |
| `PKG_OVER_LIVE` | the live plugins were neither the package's nor a verified OTA set; the package's replace them (an older PKG over an OTA update looks like this) |
| `PLUGIN_INI_REPAIR` | a pushed set is kept, `plugins.ini` is repaired |
| `PLUGIN_UNCHECKED` | the plugins could not be checked; nothing is changed |
| `DEV_PUSH` | a set pushed from the PC is kept |
| `DEV_PUSH_BAD` | a pushed set does not match its list; the package's plugins are installed |
| `DEV_PUSH_OTHER` | a pushed set was for another package; the package's plugins are installed |
| `OTA_UPDATED` | an OTA update was installed |
| `ROLLBACK_USER` | the player restored the previous version |
| `UPDATE_HEALTH_BAD` | the launcher offered the rollback (a game failed after the update) |

A plugin older than 2.37-beta20 has no reader and sends no `apply_reason`.

Strings: the plugin writes only characters the server's free-text set accepts (letters, digits, space and
`_.,:;()[]{}=+-/%#!?*@|~^$`), so no JSON escape is ever needed. A control byte or a byte ≥ 0x7f becomes `?`. A
quote, apostrophe, backslash, backtick, `<`, `>` or `&` becomes `_` (a game's thread name or a boot stage such as
`alloc gpu -> ...` may contain them). Each string is cut to the server's maximum length for its key. `module` keeps
the name part (at most 40 chars, other characters become `_`) and a `[segN]` or `[N]` suffix; any other suffix is
dropped. If a value still fails the server's check, the server drops that key only.

Floats are written with one decimal (rounded half up) without float formatting, because the crash handler uses the
same code.

## Log bundle

A session can show a hidden failure that the session keys cannot explain. Then the server asks that console for one
log bundle of that game, in the session answer.

1. The server answers `200 OK #XXXXXX bundle=1` (the normal answer plus ` bundle=1`) when all of these hold:
   - The session, judged with the other launches of the same console and game, has one of the flags `NO_FIRST_FRAME`,
     `FG_INACTIVE`, `LOW_FPS_LOCK`, `HANG`, `LADDER_GIVEUP`, `RELAUNCH_LOOP`. A later launch that shows an earlier one
     hung counts too (`HANG` is known only then).
   - That console got no ask for that game in the last 24 h.
   - All consoles together got fewer than 30 asks in the last hour (`--bundle-per-hour`, 0 = never).
   An older launcher ignores the extra word: it checks only for `200`.
2. The launcher keeps the first ask of a start in `/data/bb_probe/bundle_pending` (the CUSA line, then the session
   JSON). A newer ask replaces an older one.
3. In the same start and inside the same 5 s session time budget, it sends one bundle: `POST /api/v1/report` with
   `X-VCFG-Kind: bundle`, `X-VCFG-Title: <CUSA>` and `X-VCFG-Console: <VCFG ID>`.
   - It sends only when it would send sessions (`auto_send=1` and a host). The in-app L2 toggle only flips
     `auto_send`; the launcher has no other privacy level.
   - With under 1.5 s of the budget left, or after a network failure in the session upload, it keeps the ask for a
     later start.
   - It deletes the ask after a 2xx answer, and after 400 or 413. It keeps it on any other answer.
4. The body is plain text, at most 256 KB:
   - Header lines `Title: <CUSA>`, `Version: <launcher version>`, `Console: <VCFG ID>`, `Plugin: <vcfg_ver of the
     session>` (or `unknown`).
   - The session JSON.
   - The last part of each file, cut at a line start: `probe.log` (96 KB), `trace-<CUSA>.txt` (64 KB),
     `boot-<CUSA>.txt` (32 KB), `config-<CUSA>.ini` (8 KB), `adapt-<CUSA>.ini` (8 KB). Files of other games are not
     sent.
   - Lines with the user number (`pad poll: user`, `uid=`) or a game's name (`title '...'`), written by older builds,
     are left out, with a count. IPv4 addresses have each digit replaced by `x`.
5. The server saves the bundle as `{ts}_bundle_{cid}_{pluginver}_{digest}.txt` under the CUSA folder. It does not
   index it as a crash and does not forward it to Telegram or Discord.

## Never sent

- PSN `userId`.
- LAN IP addresses.
- `/user` listings.
- Raw files.
- Game names: CUSA only.

## Server storage

The data is in SQLite in WAL mode, at `/opt/vcfg_telemetry/vcfg.db` (configurable).

- `sessions`: one row per (`console_id`, `boot`). A later upload replaces the earlier one. Rows are kept 30 days.
  Folding into `daily_title_stats` takes whole UTC days only (by first receive time); the day on the 30-day boundary
  waits for the next run. The `consoles` count of a day is exact, because a day is folded once.
- `crashes`: crashes parsed from `kind=crash`/`manual` and from sessions. Kept forever.
- `daily_title_stats`: totals per (date, `cusa`, `vcfg_ver`, `neo`, `preset`, `fg`), with a counter for each hidden-failure flag. Kept forever.
- `titles`: `cusa` and priority.
- `bundle_grants`: the last log bundle ask per (`console_id`, `cusa`), for the 24 h and hourly limits.

Hidden-failure flags are computed on the server:

- `HANG`
- `NO_FIRST_FRAME`
- `RELAUNCH_LOOP`
- `FG_INACTIVE`
- `LOW_FPS_LOCK`
- `LADDER_GIVEUP`
- `QUICK_QUIT`

`HANG` and `RELAUNCH_LOOP` compare `start_ts` of sessions of the same `console_id` and `cusa`: `HANG` = the session
ended `running` and a later launch started within its `secs` + 600 s; `RELAUNCH_LOOP` = 3 or more short launches
(< 120 s) started within ±600 s. A session without `start_ts` gets neither flag.

## Open questions (need owner answers; draft defaults in brackets)

1. Field list. [All fields above.]
2. Does `plugin_unload` run when the game is closed from the PS menu? [Unknown. Console check pending. A missing `exit` counts as `unknown`.]
3. Is the FPS gain formula right for all modes, mode 8 included? [`output = native + hits/s`, to verify.]
4. Rotation limits. [10 GB raw, 2 GB DB, 30 days, all configurable.]
5. Public page, or team only? [Team only.]
6. Game names on the page? [CUSA only.]
