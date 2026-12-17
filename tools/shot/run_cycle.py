#!/usr/bin/env python3
"""One unattended test run of a game on the PS4.

  run_cycle.py CUSAxxxxx [--seconds 180] [--play-after 60] [--shot-at SEC[,SEC...]] [--shot-count K] [--shot-tier]
                         [--push <worktree>/scan2] [--out DIR]
                         [--drive auto|route|none] [--routes-dir DIR] [--shots 2] [--shot-gap 15] [--after-gameplay 150]

  1. the console must answer and NOTHING may be running on it: a busy console means the run is skipped (exit 2);
     an application somebody else opened is never closed;
  2. unread command files of an earlier run are removed; the live log receiver (klog_live.py) must be running;
  3. --push: put the freshly built plugins on the console (stand/deploy/push_plugins.py);
  4. sys launch CUSAxxxxx (vctl through the BinLoader, no dialog); the run keeps the app id of ITS launch and waits
     (bounded) until the console names the title; if it does not: stop and say to look at the screen;
  5. --play-after N: N seconds later the plugin replays route-<TITLE>.bin; the run goes on only when the plugin's
     log confirms the replay started;
  6. --shot-at SEC[,SEC...]: at those seconds of the route replay (or after launch if --play-after 0), sends
     `shot K [tier]` via ps4ctl.shot(), downloads SHA-verified raw triples into out/shot_XX/, removes them from
     the console after verification, and converts them to PNG + 3-up strip + heat map (not combined with --drive);
  6a. after --seconds, and also after any error or Ctrl+C once the game was launched: sys kill with that app id
     (another app in front is left alone), then the console must name no running title;
  7. /data/bb_probe/{probe.log,probe.prev.log,*-<TITLE>*} and the run's part of the live plugin log go to
     <scan_dir>/auto-<date>-<time>-<TITLE>/, with run.json: every step, its result, the files really received.
  8. --drive (dev build only): after the launch wait for `REMOTE: dev build` in the live log, then drive the game to
     gameplay: `route` uploads <routes-dir>/route-<TITLE>.bin and sends `play` (error if the file is missing); `auto`
     does the same when that file exists, else sends `auto <TITLE>` (the plugin's autopilot). Once the log says
     gameplay (or the route ended) `shot 1` is taken --shots times, --shot-gap s apart (PNGs in <out>/shots/, hashes in
     <out>/shots.json) and the run is kept open --after-gameplay s longer (at most --seconds + 180 in total). A giveup
     line ends the wait early. Reaching gameplay is NOT judged here: stand_queue applies l3/gameplay.py to the logs.
Exit codes: 0 = every step confirmed; 1 = a step failed (run.json says which); 2 = skipped, the console was busy;
3 = the launch outcome is unknown (a game may be open and was not closed): the owner must look at the console.
"""
import argparse
import ftplib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "pipeline" / "l3"))   # gameplay.py
import ps4ctl   # noqa: E402  (also puts the vcfg-lab stand dir on sys.path: $VCFG_STAND or ../vcfg-lab/stand)
import gameplay   # noqa: E402
import state as gstate   # noqa: E402

def parse_shot_at(spec: str) -> list:
    """Parse '--shot-at SEC[,SEC...]' into a sorted list of unique non-negative floats."""
    if not spec or not spec.strip():
        return []
    out = []
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            raise ValueError("empty entry in --shot-at")
        v = float(tok)
        if v < 0.0 or v > 7200.0:
            raise ValueError(f"--shot-at value out of range: {tok}")
        out.append(v)
    return sorted(set(out))


DEFAULT_ROUTES = "/home/pavel/Desktop/ps/telemetry/routes"
DEV_LINE = "REMOTE: dev build"
PADHOOK_LINE = "PADHOOK: hooked"
PAD_HOOK = "pad_hook"
LAUNCHER_BUILD = "launcher_build"


def collect(title: str, out: Path) -> tuple:
    """Download the run's files. Returns (received names, failed names); a partial file is not left behind."""
    got, failed = [], []
    ftp = ps4ctl._ftp()
    try:
        names = ps4ctl._names(ftp)
        want = [n for n in names if n in ("probe.log", "probe.prev.log") or (title in n and not n.startswith(("config-", "route-", "shot-")))]
        for n in want:
            p = out / n
            try:
                with open(p, "wb") as f:
                    ftp.retrbinary(f"RETR {ps4ctl.DIR}/{n}", f.write)
                got.append(n)
            except ftplib.all_errors as e:
                p.unlink(missing_ok=True)
                failed.append(f"{n}: {e}")
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            pass
    return got, failed


def replay_outcome(live: str) -> tuple:
    """How the route replay ended, by the plugin's own lines in the live log of this run: (ok, note).

    ok only when the plugin said the route was played to its end and neither lost the game at a marker nor left
    events undelivered. No end line at all (the run was shorter than the route, or the log was lost) is NOT ok:
    a replay nobody saw the end of is not a confirmed replay (the runs of 2026-11-18 17:57 and 20:26 returned 0
    while the game stood in the main menu)."""
    rem = [ln for ln in live.splitlines() if "REMOTE:" in ln]
    end = [ln for ln in rem if "route played to the end" in ln]
    lost = [ln for ln in rem if "LOST THE GAME" in ln]
    undelivered = [ln for ln in rem if "NOT delivered" in ln]
    passed = [ln for ln in rem if "game-state markers passed" in ln]
    tail = lambda ln: ln.split("REMOTE:", 1)[1].strip()[:200]
    if lost:
        return False, tail(lost[0])
    if not end:
        return False, "the plugin never said the route ended (the run is shorter than the route, or the game left)"
    if undelivered:
        return False, tail(undelivered[0])
    return True, tail(passed[-1]) if passed else tail(end[-1])


def pick_drive(drive: str, title: str, routes_dir: str) -> tuple:
    """('route', path) | ('auto', None) | ('none', None). `route` needs the file; `auto` uses it when it exists."""
    if drive == "none":
        return "none", None
    p = Path(routes_dir) / f"route-{title}.bin"
    if p.is_file():
        return "route", p
    if drive == "route":
        raise FileNotFoundError(f"drive=route but {p} does not exist")
    return "auto", None


def upload_route(title: str, path: Path) -> None:
    """Put the route on the console whole (temporary name, then rename), where the plugin's `play` reads it."""
    import io
    ftp = ps4ctl._ftp()
    try:
        name = f"route-{title}.bin"
        tmp = f"{name}.{ps4ctl.secrets.token_hex(4)}.tmp"
        ftp.storbinary(f"STOR {ps4ctl.DIR}/{tmp}", io.BytesIO(path.read_bytes()))
        if name in ps4ctl._names(ftp):
            ftp.delete(f"{ps4ctl.DIR}/{name}")
        ftp.rename(f"{ps4ctl.DIR}/{tmp}", f"{ps4ctl.DIR}/{name}")
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            pass


def wait_log(mark, pred, seconds: float, poll: float = 2.0) -> bool:
    end = time.time() + seconds
    while True:
        if pred(ps4ctl.live_since(mark)):
            return True
        if time.time() >= end:
            return False
        time.sleep(poll)


def wait_line(mark, key: str, title: str, seconds: float, base="", poll: float = 2.0) -> str:
    """Wait for a plugin line containing `key`; returns the source that showed it ('live', 'probe.log') or ''.

    The live log (this run's part) is read every `poll` s; probe.log, whose lines come from every run, only for
    this launch (what it gained since `base`) and for the title id, and over FTP every ps4ctl.PROBE_POLL s at most.
    base None (probe.log was not readable before the launch): probe.log is not used."""
    end = time.time() + seconds
    while True:
        if key in ps4ctl.live_since(mark):
            return "live"
        got = ps4ctl.probe_new(base, max(ps4ctl.PROBE_POLL, poll))
        if got is not None and ps4ctl.has_line(got, key, title):
            return "probe.log"
        if time.time() >= end:
            return ""
        time.sleep(poll)


def ensure_pad_hook(journal: dict) -> None:
    """Drive runs need the launcher build marker and the pad_hook flag file on the console; creates the flag when absent.
    Raises RuntimeError (clear message) when launcher_build is missing."""
    ftp = ps4ctl._ftp()
    try:
        names = ps4ctl._names(ftp)
        if LAUNCHER_BUILD not in names:
            raise RuntimeError(f"{ps4ctl.DIR}/{LAUNCHER_BUILD} is missing on the console: the launcher is not "
                               "installed or is too old, nothing launched")
        if PAD_HOOK in names:
            journal["pad_hook"] = "already there"
        else:
            import io
            ftp.storbinary(f"STOR {ps4ctl.DIR}/{PAD_HOOK}", io.BytesIO(b""))
            journal["pad_hook"] = "created"
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            pass


class _NotReady(Exception):
    pass


def remove_pad_hook() -> None:
    ftp = ps4ctl._ftp()
    try:
        ftp.delete(f"{ps4ctl.DIR}/{PAD_HOOK}")
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            pass


def shot_record(sdir: Path, rc: int, refused: str = "") -> dict:
    """One shot's entry for shots.json: capture time, the real frame's (plane a) SHA-256, PNG names."""
    rec = {"t": time.time(), "rc": rc, "sha": "", "dir": sdir.name, "png": []}
    if refused:
        rec["refused"] = refused      # the plugin refused the shot (not a failed capture): its reason
    try:
        meta = json.loads(sorted(sdir.glob("shot-*.json"))[0].read_text(encoding="utf-8"))
        rec["sha"] = meta["planes"]["a"]["sha256"] if rc == 0 else ""
    except (OSError, IndexError, KeyError, ValueError):
        pass
    rec["png"] = sorted(p.name for p in sdir.rglob("*.png"))
    return rec


def ps4ctl_running_title(title: str, st) -> str:
    """The CUSA the status names as running. A status that names none while our title runs (ps4ctl.running falls back
    to the launched app id) counts as `title`, so classify does not call it a CRASH."""
    if not st:
        return ""
    return st.get("title", "") or (title if ps4ctl.running(title, st) else "")


STATE_WAIT = 60.0     # s the state gate waits for a state that is not `unknown` (DEVFPS lines come every 10 s)


def state_gate(a, mark, kmark, probe_base, journal: dict, step) -> bool:
    """Before the drive: classify the game (l3/state.py). menu / gameplay -> True (drive on). A dialog gets one Cross press
    and one more look. crash / unknown -> False; journal["state"] = {state, reason, pressed} is what stand_queue acts on."""
    def evidence():
        st = ps4ctl.status()
        got = ps4ctl.probe_new(probe_base, force=True)
        return gstate.Evidence(a.title, klog=ps4ctl.klog_since(kmark),
                               probe=ps4ctl.live_since(mark) + "\n" + (got or ""),
                               running=ps4ctl_running_title(a.title, st), status_ok=bool(st))
    end = time.time() + STATE_WAIT
    while True:
        s, why, pressed = gstate.settle(evidence, lambda: ps4ctl.tap_cross(a.title))
        if s != gstate.UNKNOWN or pressed or time.time() >= end:
            break
        time.sleep(5.0)
    journal["state"] = {"state": s, "reason": why, "pressed": pressed}
    ok = s in (gstate.MENU, gstate.GAMEPLAY)
    step("game state", ok, f"{s}: {why}")
    return ok


def post_run_crash(a, mark, kmark, probe_base, journal: dict, step) -> bool:
    """After the drive: classify again from the klog since the launch. A crash replaces journal["state"] (same shape as the
    gate's, plus post_run) so stand_queue does its CRASH handling; True = crashed. Anything else leaves the gate's state."""
    st = ps4ctl.status()
    got = ps4ctl.probe_new(probe_base)    # rate-limited like the drive loop's reads; the klog is the crash evidence
    ev = gstate.Evidence(a.title, klog=ps4ctl.klog_since(kmark), probe=ps4ctl.live_since(mark) + "\n" + (got or ""),
                         running=ps4ctl_running_title(a.title, st), status_ok=bool(st))
    s, why = gstate.classify(ev)
    if s != gstate.CRASH:
        return False
    journal["state"] = {"state": s, "reason": why, "pressed": False, "post_run": True}
    step("game state after the run", False, f"{s}: {why}")
    return True


def dev_plugin_answers(a) -> bool:
    """The `REMOTE: dev build` line can be lost by the plugin's log queue. A `stop` that the plugin reads and answers
    (`REMOTE: stop (mode ...`) proves the same: the dev plugin is there and obeys commands."""
    try:
        return ps4ctl.remote("ping", expect_title=a.title) == 0
    except (*ftplib.all_errors, ps4ctl.Busy):
        return False


def drive_loop(a, out: Path, mark, journal: dict, step, t_launch: float, how: str, probe_base=None) -> None:
    """Wait for gameplay / giveup, take the shots, hold the run open until the deadline. Writes journal['drive']
    and <out>/shots.json; never fails the run for a game that did not reach gameplay (that is NO GAMEPLAY).
    The state is read from this run's live log plus what probe.log gained since `probe_base` (taken before the
    launch): on some consoles the plugin lines reach probe.log only."""
    deadline = t_launch + a.seconds
    hard = t_launch + a.seconds + 180
    shots, t_play, last_shot, tries, outcome = [], None, 0.0, 0, "timeout"
    probe = ""
    while time.time() < deadline:
        got = ps4ctl.probe_new(probe_base)
        probe = probe if got is None else got
        text = ps4ctl.live_since(mark) + "\n" + probe
        st = gameplay.state(text)
        if st == "giveup":
            outcome = "giveup"
            break
        if st == "gameplay" and t_play is None:
            t_play = time.time()
            outcome = "gameplay"
            deadline = min(max(deadline, t_play + a.after_gameplay), hard)
        got = [s for s in shots if s["sha"]]
        if (t_play is not None and len(got) < a.shots and tries < a.shots + 3
                and time.time() - t_play >= 3 and time.time() - last_shot >= a.shot_gap
                and deadline - time.time() > 5):
            sdir = out / "shots" / f"shot_{len(shots):02d}"
            tries += 1
            try:
                rc = ps4ctl.shot(k=1, expect_title=a.title, out=sdir, convert=True)
            except ftplib.all_errors as e:
                print("shot FTP error:", e)
                rc = 1
            except Exception as e:      # noqa: BLE001 - the PNG conversion failed after the verified download
                print("shot: PNG conversion failed:", e)
                rc = 0 if list(sdir.glob("shot-*.json")) else 1
            last_shot = time.time()
            shots.append(shot_record(sdir, rc, ps4ctl.LAST_SHOT_REFUSAL if rc == 1 else ""))
            (out / "shots.json").write_text(json.dumps(shots, indent=1), encoding="utf-8")
            if rc == 3:
                tries = 99       # outcome unknown: not repeated
        time.sleep(3.0)
    journal["drive"] = {"how": how, "outcome": outcome, "shots": len(shots)}
    step("drive " + how, True, f"{outcome}; {len([s for s in shots if s['sha']])} shot(s) with hashes")
    (out / "shots.json").write_text(json.dumps(shots, indent=1), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--play-after", type=int, default=0)
    ap.add_argument("--push", default="")
    ap.add_argument("--shot-at", default="", help="comma-separated seconds into the replay (or run) to trigger shot")
    ap.add_argument("--shot-count", type=int, default=3, help="frames per shot (1..8, default 3)")
    ap.add_argument("--shot-tier", action="store_true", help="wait up to 20 s for governor tier > 0 before each shot")
    ap.add_argument("--dev", action="store_true", help="push the dev build of the classic plugin (needed for --play-after / --shot-at)")
    ap.add_argument("--out", default="")
    ap.add_argument("--drive", choices=("auto", "route", "none"), default="none")
    ap.add_argument("--routes-dir", default=DEFAULT_ROUTES)
    ap.add_argument("--shots", type=int, default=2)
    ap.add_argument("--shot-gap", type=float, default=15.0)
    ap.add_argument("--after-gameplay", type=int, default=150)
    a = ap.parse_args()
    if not ps4ctl.TITLE_RE.match(a.title):
        print("a title id is CUSA and five digits")
        return 2
    try:
        ps4ctl.own_console()
    except ps4ctl.Busy as e:
        print(e)
        return 2

    if not (1 <= a.shot_count <= 8):
        print("--shot-count must be 1..8")
        return 2
    try:
        shot_times = parse_shot_at(a.shot_at)
    except ValueError as e:
        print(e)
        return 2
    if shot_times and a.drive != "none":
        print("--shot-at cannot be combined with --drive (use --shots)")
        return 2
    if a.drive != "none":
        try:
            how, route = pick_drive(a.drive, a.title, a.routes_dir)
        except FileNotFoundError as e:
            print(e)
            return 2
    else:
        how, route = "none", None
    out = Path(a.out) if a.out else ps4ctl.SHOT_ROOT / f"auto-{time.strftime('%Y%m%d-%H%M%S')}-{a.title}"
    out.mkdir(parents=True, exist_ok=True)
    journal = {"title": a.title, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": [], "result": "running"}

    def step(name: str, ok: bool, note: str = "") -> bool:
        journal["steps"].append({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "step": name, "ok": bool(ok), "note": note})
        (out / "run.json").write_text(json.dumps(journal, indent=1), encoding="utf-8")
        print(("ok   " if ok else "FAIL ") + name + (": " + note if note else ""), flush=True)
        return ok

    def finish(result: str, rc: int) -> int:
        journal["result"] = result
        journal["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        (out / "run.json").write_text(json.dumps(journal, indent=1), encoding="utf-8")
        print(f"run of {a.title}: {result} ({out})")
        return rc

    st = ps4ctl.status()
    if not step("console awake", ps4ctl.awake(st), st.get("state", "no answer")):
        return finish("the console does not answer or is in rest mode", 1)
    big = 0 if st.get("title") else ps4ctl.big_app_id()
    busy = st.get("title", "") or (f"app id {big:08x} (the status names no title)" if big else "")
    if not step("console free", not busy, busy):
        return finish("skipped: an application is running, it is not ours to close", 2)
    if not step("live log receiver", ps4ctl.klog_receiver_alive(), "klog_live.py"):
        return finish("klog_live.py is not running: the run would not be seen", 1)
    try:
        step("stale commands removed", True, ", ".join(ps4ctl.clear_commands()) or "none")
    except ftplib.all_errors as e:
        step("stale commands removed", False, str(e))
        return finish("FTP error before the launch", 1)
    if a.push:
        # a route can only be replayed by the dev build: a push before a replay is a push of the dev build
        dev = ["--dev"] if (a.dev or a.play_after > 0 or a.drive != "none" or bool(shot_times)) else []
        rc = subprocess.run([sys.executable, str(ps4ctl.STAND / "deploy" / "push_plugins.py"), a.push, *dev]).returncode
        if not step("plugins pushed", rc == 0, a.push + (" --dev" if dev else "")):
            return finish("the plugin push failed: nothing launched", 1)

    probe_base = None
    mark = None
    failed = False
    unknown_launch = False
    no_pad = False
    not_ready = False
    started = {}      # 'app_id' appears the moment the launch answers: an interrupted wait still knows what to close
    try:
        if how != "none":
            try:
                ensure_pad_hook(journal)
            except (RuntimeError, *ftplib.all_errors) as e:
                step("pad hook flag", False, str(e))
                not_ready = True
                raise _NotReady
            step("pad hook flag", True, f"{PAD_HOOK} {journal['pad_hook']}")
            probe_base = ps4ctl.probe_log() or None
            if probe_base is None:
                print("note: probe.log could not be read before the launch: only the live log is used for the dev and pad hook lines", flush=True)
        mark = ps4ctl.live_mark()
        kmark = ps4ctl.klog_mark()
        rc, _ = ps4ctl.sys_launch(a.title, state=started)
        note = f"app id {started['app_id']:08x}" if started.get("app_id") else "no app id"
        if rc == 3:
            # the launch may have happened, but nothing proves which app is ours: it is NOT closed by its title and
            # the launch is not repeated. The journal says so, with what the console shows now.
            unknown_launch = True
            seen = ps4ctl.status()
            shows = ("NO ANSWER from the console (its state was not observed)" if not seen
                     else f"running title {seen['title']}" if seen.get("title") else f"no running title (state {seen.get('code')})")
            note = (f"OUTCOME UNKNOWN (code 3): the game may be running and is NOT closed by this run; "
                    f"the console shows: {shows} - CHECK THE CONSOLE")
            journal["needs_owner"] = "the launch outcome is unknown: look at the console, a game may be open"
        if not step("launch", rc == 0, note):
            failed = True
        else:
            left = a.seconds
            t_launch = time.time()
            if how != "none":
                src = wait_line(mark, DEV_LINE, a.title, min(150, left), probe_base)
                if not src and dev_plugin_answers(a):
                    src = "a stop probe (the line was lost, the dev plugin answers)"
                if not step("dev build line", bool(src), f"{DEV_LINE} (seen in {src})" if src else DEV_LINE):
                    failed = True        # a command sent before this line is deleted unread
                elif not wait_line(mark, PADHOOK_LINE, "", 30, probe_base):
                    journal["no_gameplay"] = "pad hook not installed"
                    step("pad hook line", True, f"no `{PADHOOK_LINE}`: NO GAMEPLAY, pad hook not installed; the game is closed without driving it")
                    no_pad = True
                elif not state_gate(a, mark, kmark, probe_base, journal, step):
                    failed = True        # crash / unknown: the drive is not started; stand_queue reads journal["state"]
                elif route is not None:
                    upload_route(a.title, route)
                    sent = ps4ctl.remote("play", expect_title=a.title) == 0
                    step("route uploaded + play", sent, str(route))
                    failed = failed or not sent
                else:
                    sent = ps4ctl.remote("auto", expect_title=a.title) == 0
                    step("autopilot started", sent, f"auto {a.title}")
                    failed = failed or not sent
                if not failed and not no_pad:
                    drive_loop(a, out, mark, journal, step, t_launch, how, probe_base)
                    left = 0
                    if post_run_crash(a, mark, kmark, probe_base, journal, step):
                        failed = True    # stand_queue reads journal["state"] (crash): excerpt, coredumps, CRASH row, next title
            if not failed and a.play_after > 0 and how == "none":
                time.sleep(min(a.play_after, left))
                left -= min(a.play_after, left)
                if not step("route replay started", ps4ctl.remote("play", expect_title=a.title) == 0):
                    failed = True        # the log would show a standing menu, not the route
            if not failed:
                if how == "none" and not no_pad:
                    run_end = t_launch + a.seconds
                    phase_t0 = time.time()
                    for idx, sec in enumerate(shot_times):
                        target_t = phase_t0 + sec
                        if target_t > run_end:
                            step(f"shot #{idx + 1} at +{sec:g}s", False, "scheduled past --seconds")
                            failed = True
                            break
                        if target_t > time.time():
                            time.sleep(target_t - time.time())
                        sdir = out / f"shot_{idx:02d}_t{int(round(sec))}s"
                        src = ps4ctl.shot(k=a.shot_count, tier=a.shot_tier, expect_title=a.title, out=sdir, convert=True)
                        if not step(f"shot #{idx + 1} at +{sec:g}s", src == 0, f"K={a.shot_count} tier={int(a.shot_tier)} rc={src} dir={sdir.name}"):
                            failed = True
                    time.sleep(max(run_end - time.time(), 0))
                if not step("still the running title", ps4ctl.running(a.title)):
                    failed = True
    except _NotReady:
        pass
    except KeyboardInterrupt:
        step("interrupted", False, "Ctrl+C")
        failed = True
    except (*ftplib.all_errors, ps4ctl.Busy) as e:
        step("error", False, repr(e))
        failed = True
    finally:
        if journal.get("pad_hook") == "created":
            try:
                remove_pad_hook()
                step("pad hook flag removed", True, PAD_HOOK)
            except Exception as e:
                step("pad hook flag removed", False, repr(e))
                failed = True
        app_id = started.get("app_id", 0)
        if app_id:
            try:
                closed = ps4ctl.sys_kill(a.title, app_id) == 0
            except ftplib.all_errors as e:
                print("kill:", e)
                closed = False
            if not step("game closed", closed, f"app id {app_id:08x}"):
                failed = True
                print(f"THE GAME MAY STILL BE OPEN (running: {ps4ctl.status().get('title', '-')}). Look at the console.")
        try:
            ps4ctl.clear_commands()
        except ftplib.all_errors:
            pass

    if not_ready:
        return finish("FAILED: the console is not ready for a drive run", 1)

    try:
        got, lost = collect(a.title, out)
    except ftplib.all_errors as e:
        got, lost = [], [str(e)]
    journal["files"] = got
    if not step("logs downloaded", bool(got) and not lost, f"{len(got)} received" + ("; failed: " + "; ".join(lost) if lost else "")):
        failed = True
    part = ps4ctl.live_since(mark) if mark else ""
    (out / "live-vcfg.log").write_text(part, encoding="utf-8")
    if not step("live log part", bool(part.strip()), f"{len(part.splitlines())} lines"):
        failed = True
    if a.play_after > 0 and how == "none" and "route replay started" in [s["step"] for s in journal["steps"] if s["ok"]]:
        ok, note = replay_outcome(part)
        if not step("route replayed to its end", ok, note):
            failed = True
    if unknown_launch:
        return finish("FAILED: LAUNCH OUTCOME UNKNOWN - CHECK THE CONSOLE, A GAME MAY BE OPEN", 3)
    return finish("FAILED" if failed else "done", 1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
