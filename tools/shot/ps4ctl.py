#!/usr/bin/env python3
"""Remote control of a VCFG test run on the PS4 from the PC (needs a build with remote control: 2.37-auto1 or later).

  ps4ctl.py status              is the console up, which title is running (the console's own discovery answer)
  ps4ctl.py rec | stop | play   the plugin (a dev build: push_plugins.py --dev) in the running game: record the pad /
                                stop / replay route-<TITLE>.bin
  ps4ctl.py auto                the plugin (dev build) drives the running game to gameplay: taps Cross every 2 s
                                (Options once per 30 s without a game-state change); the log says
                                'AUTOPILOT: gameplay' (30/60 fps held 20 s with FG on) or 'AUTOPILOT: giveup' (5 min);
                                'stop' / 'quit' end it
  ps4ctl.py shot [K] [tier] [--out DIR] [--no-convert]
                                capture K (1..8, default 3) consecutive live generated triples (A, G, B) + JSON,
                                optionally waiting up to 20 s for governor tier > 0; downloads into DIR, verifies
                                SHA-256 before removing console files, and converts to PNG + 3-up strip + heat map
  ps4ctl.py tap                 press Cross once in the running game (dev build): the `tap` remote command, one ~100 ms press
  ps4ctl.py quit                the plugin closes the running game (to the home screen)
  ps4ctl.py route CUSAxxxxx     download the recorded route to E:/ngfg/telemetry/routes/
  ps4ctl.py sys probe           vctl through the console's BinLoader (9090): resolve the exported names; reads no
                                memory of the system, calls nothing
  ps4ctl.py sys appid CUSAxxxxx | sys kill CUSAxxxxx | sys launch CUSAxxxxx
                                one system call per run, no launcher and no dialog; the answer is printed

Exit codes: 0 = the command did what it says AND the console's state confirms it; 1 = refused / failed / not confirmed;
2 = usage; 3 = the outcome is unknown (no answer for this request): look at the console, the command is NOT repeated.

Rules built in (review of 2026-11-18):
 - one owner: a second ps4ctl / run_cycle on this PC is refused while one holds the console (a local lock);
 - every vctl / shot call carries a request number; only the answer with that number counts, an old or foreign answer is
   'unknown'. The vctl command travels INSIDE the payload: vctl.bin is read once, its sha256 (and the source's) must
   be the recorded pair, the command is written into the payload's own slot in that in-memory copy and exactly those
   bytes are sent - no command file, nothing anybody else can swap on the console, nothing left to fire later;
 - plugin commands (remote.txt) are published whole (temporary name, then rename) and an unread one is removed, so
   it can not fire later in another game;
 - shot files on the console are removed ONLY after every plane passes byte-length and SHA-256 verification locally;
 - 'sys kill' closes only the app whose id was read while the console itself named that title before and after;
   another application in front is never closed;
 - 'sys launch' is refused while any application runs; after it the state is checked: if the title is not running
   the message says to LOOK AT THE SCREEN (a system dialog may be open - the incident of 2026-11-18).
Plugin commands are files in /data/bb_probe (FTP 2121, the folder the plugin already uses). Nothing else is written.
"""
import ftplib
import hashlib
import io
import json
import re
import secrets
import socket
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))



def stand_dir() -> Path:
    """The vcfg-lab stand (stand_config.py): $VCFG_STAND, else ../vcfg-lab/stand next to this repo (as stand_queue.py)."""
    import os
    return Path(os.environ["VCFG_STAND"]) if os.environ.get("VCFG_STAND") else HERE.parents[2] / "vcfg-lab" / "stand"


STAND = stand_dir()
DIR = "/data/bb_probe"


_cfg_mod = None


def stand_cfg():
    """stand_config of the vcfg-lab stand, imported on first use: importing ps4ctl needs no stand."""
    global _cfg_mod
    if _cfg_mod is None:
        sys.path.insert(0, str(STAND))      # console address, ports, data dirs and the vctl worktree come from stand.json
        import stand_config
        _cfg_mod = stand_config
    return _cfg_mod


def _auto_tree() -> Path:
    c = stand_cfg()
    return c.worktree(c.get("auto_worktree"))


_LAZY = {
    "HOST": lambda: stand_cfg().get("host"),
    "BINLOADER_PORT": lambda: stand_cfg().get("binloader_port"),
    "FTP_PORT": lambda: stand_cfg().get("ftp_port"),
    "ROUTES": lambda: stand_cfg().path("telemetry_dir") / "routes",
    "LIVE": lambda: stand_cfg().path("telemetry_dir") / "live",
    "SHOT_ROOT": lambda: stand_cfg().path("scan_dir"),
    "VCTL_BIN": lambda: _auto_tree() / "build/vctl/vctl.bin",
    "VCTL_SRC": lambda: _auto_tree() / "tools/vctl/vctl.c",
    "VCTL_REC": lambda: _auto_tree() / "tools/vctl/BUILD.sha256",
}


def _v(name: str):
    g = globals()
    if name not in g:
        g[name] = _LAZY[name]()
    return g[name]


def __getattr__(name: str):
    if name in _LAZY:
        return _v(name)
    raise AttributeError(name)


OWNER_PORT, KLOG_PORT = 32322, 32321      # local mutexes: this console's control owner / its one klog receiver
TITLE_RE = re.compile(r"CUSA\d{5}\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
CRC32_RE = re.compile(r"[0-9a-f]{8}\Z")

_owner = None


class Busy(RuntimeError):
    pass


def own_console() -> None:
    """Become the only controller of the console on this PC (held until the process ends)."""
    global _owner
    if _owner is not None:
        return
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", OWNER_PORT))
    except OSError:
        s.close()
        raise Busy("another ps4ctl / run_cycle holds the console: wait for it to finish") from None
    s.listen(1)
    _owner = s


def klog_receiver_alive() -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", KLOG_PORT))
    except OSError:
        return True
    finally:
        s.close()
    return False


def status() -> dict:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    try:
        s.sendto(b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00020020\n", (_v("HOST"), 987))
        data, sender = s.recvfrom(2048)
    except OSError:
        return {}
    finally:
        s.close()
    if sender[0] != _v("HOST") or not data.startswith(b"HTTP/1.1 "):
        return {}                      # not the console's own answer: the state is unknown
    out = {"state": data.split(b"\n", 1)[0].decode("ascii", "replace").strip()}
    out["code"] = (out["state"].split(" ") + ["", ""])[1]        # 'HTTP/1.1 200 Ok' -> '200' (awake), '620' = rest mode
    for line in data.decode("ascii", "replace").splitlines()[1:]:
        k, _, v = line.partition(":")
        if k.strip().lower() == "running-app-titleid":
            out["title"] = v.strip()
    return out


def awake(st: dict) -> bool:
    return st.get("code") == "200"


def wait_title(want: str, seconds: float) -> bool:
    """True when the console names `want` as the running title ('' = nothing runs) within the time."""
    end = time.time() + seconds
    while True:
        st = status()
        if awake(st) and st.get("title", "") == want:     # 'nothing runs' counts only from an awake console
            return True
        if time.time() >= end:
            return False
        time.sleep(1.0)


_OURS = {}      # title -> app id of the launch this process made (sys_launch)


def big_app_id(title: str = "CUSA00000") -> int:
    """The app id of the running game by vctl (0 = none or unknown). For a console whose discovery answer names no
    running title (seen 27.11 after a reboot: 'running-app-titleid' absent while a game ran)."""
    rel = lnc_rel()
    if not rel:
        return 0
    r = vctl("appid", title, rel)
    v = r.get("value")
    return v if r["code"] == "VCTL-APPID" and v and 0 < v < 0x80000000 else 0


def running(title: str, st: dict = None) -> bool:
    """True when `title` runs: the console names it, or it names nothing and the running game's app id is the one
    this process launched for that title."""
    st = status() if st is None else st
    if st.get("title"):
        return st["title"] == title
    return bool(awake(st) and _OURS.get(title) and big_app_id(title) == _OURS[title])


def _ftp() -> ftplib.FTP:
    ftp = ftplib.FTP()
    ftp.connect(_v("HOST"), _v("FTP_PORT"), timeout=10)
    ftp.login()
    return ftp


def _names(ftp: ftplib.FTP) -> list:
    """File names in /data/bb_probe. An FTP error is an error (it is NOT 'the file is gone')."""
    return [n.rsplit("/", 1)[-1] for n in ftp.nlst(DIR)]


def _publish(ftp: ftplib.FTP, name: str, text: str) -> None:
    """A command file appears whole: written under a temporary name, then renamed. An unread older one is removed."""
    if name in _names(ftp):
        ftp.delete(f"{DIR}/{name}")
    tmp = f"{name}.{secrets.token_hex(4)}.tmp"
    ftp.storbinary(f"STOR {DIR}/{tmp}", io.BytesIO(text.encode("ascii")))
    ftp.rename(f"{DIR}/{tmp}", f"{DIR}/{name}")


def clear_commands() -> list:
    """Remove command files nobody read (and temporary leftovers): they must not fire in a later game."""
    ftp = _ftp()
    gone = []
    try:
        for n in _names(ftp):
            if n in ("remote.txt", "remote_launch.txt", "vctl_cmd.txt") or re.fullmatch(r"(remote|remote_launch|vctl_cmd)\.txt\.[0-9a-f]{8}\.tmp", n):
                ftp.delete(f"{DIR}/{n}")
                gone.append(n)
    finally:
        ftp.quit()
    return gone


def live_mark() -> tuple:
    """A position in today's live plugin log (klog_live.py writes it); live_since() returns what came after."""
    day = time.strftime("%Y%m%d")
    p = _v("LIVE") / f"vcfg-{day}.log"
    return (day, p.stat().st_size if p.exists() else 0)


def live_since(mark: tuple) -> str:
    import datetime
    day, pos = mark
    out = []
    d = datetime.datetime.strptime(day, "%Y%m%d").date()
    while d <= datetime.date.today():            # a run over midnight continues in the next day's file
        p = _v("LIVE") / f"vcfg-{d.strftime('%Y%m%d')}.log"
        if p.exists():
            with open(p, "rb") as f:
                f.seek(pos if d.strftime("%Y%m%d") == day else 0)
                out.append(f.read().decode("utf-8", "replace"))
        d += datetime.timedelta(days=1)
    return "".join(out)


def klog_mark() -> tuple:
    """A position in today's klog file (every line of the console, klog_live.py writes it); klog_since() reads from it."""
    day = time.strftime("%Y%m%d")
    p = _v("LIVE") / f"klog-{day}.log"
    return (day, p.stat().st_size if p.exists() else 0)


def klog_since(mark: tuple) -> str:
    import datetime
    day, pos = mark
    out = []
    d = datetime.datetime.strptime(day, "%Y%m%d").date()
    while d <= datetime.date.today():
        p = _v("LIVE") / f"klog-{d.strftime('%Y%m%d')}.log"
        if p.exists():
            with open(p, "rb") as f:
                f.seek(pos if d.strftime("%Y%m%d") == day else 0)
                out.append(f.read().decode("utf-8", "replace"))
        d += datetime.timedelta(days=1)
    return "".join(out)


PROBE_POLL = 5.0       # probe.log is read over FTP at most this often, across all waits
_last_probe = [0.0]


def probe_log() -> str:
    """/data/bb_probe/probe.log as text; '' when it cannot be read (the live log may still show the line)."""
    buf = io.BytesIO()
    try:
        ftp = _ftp()
        try:
            ftp.retrbinary(f"RETR {DIR}/probe.log", buf.write)
        finally:
            try:
                ftp.quit()
            except ftplib.all_errors:
                pass
    except ftplib.all_errors:
        return ""
    return buf.getvalue().decode("utf-8", "replace")


def probe_since(base: str, text: str) -> str:
    """What probe.log gained since `base` was read (the whole text when the log was rotated meanwhile)."""
    return text[len(base):] if base and text.startswith(base) else text


def probe_new(base, poll: float = PROBE_POLL, force: bool = False):
    """What probe.log gained since `base`; None when base is None (probe.log was not readable before) or when it was
    read less than `poll` s ago and not `force`d (one FTP read per PROBE_POLL s across all waits)."""
    if base is None or (not force and time.time() - _last_probe[0] < poll):
        return None
    _last_probe[0] = time.time()
    return probe_since(base, probe_log())


def has_line(text: str, key: str, title: str = "") -> bool:
    """A line with `key` and, when `title` is given, the title id as a token ('... remote control on for CUSA03173')."""
    tok = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(title)}(?![A-Za-z0-9_])") if title else None
    return any(key in ln and (tok is None or tok.search(ln)) for ln in text.splitlines())


# VCTL_REC is tracked in git: sha256 of source, build; slot offset
VCTL_MARK = b"@VCTL-COMMAND-SLOT@"      # vc_slot in vctl.c: 128 bytes, the marker then zeros in the built binary
VCTL_SLOT = 128


def _find_all(data: bytes, sub: bytes) -> list:
    """Every offset of sub in data, overlapping ones too."""
    out, i = [], data.find(sub)
    while i >= 0:
        out.append(i)
        i = data.find(sub, i + 1)
    return out


def vctl_bin_verified():
    """(the bytes of vctl.bin, the slot offset), or None. Only the recorded build of the current source is ever sent:
    the file is read ONCE, and the sha256 of exactly those bytes and of the source must be the pair
    tools/vctl/build.ps1 wrote into the tracked file (a reviewer can rebuild and compare it); the marker must be at
    the recorded offset, followed by zeros to the slot's end, and nowhere else. The caller sends these bytes, not
    the file."""
    import hashlib
    try:
        lines = [ln.split() for ln in _v("VCTL_REC").read_text(encoding="ascii").splitlines() if ln.strip()]
        if [ln[1:] for ln in lines] != [["vctl.c"], ["vctl.bin"], ["slot"]]:
            return None
        rec = {ln[1]: ln[0] for ln in lines}
        data = _v("VCTL_BIN").read_bytes()
        if (rec["vctl.c"] != hashlib.sha256(_v("VCTL_SRC").read_bytes()).hexdigest()
                or rec["vctl.bin"] != hashlib.sha256(data).hexdigest()):
            return None
        if not re.fullmatch(r"[0-9]+", rec["slot"]):
            return None
        slot = int(rec["slot"])
        if (_find_all(data, VCTL_MARK) != [slot] or slot + VCTL_SLOT > len(data)
                or data[slot:slot + VCTL_SLOT] != VCTL_MARK + bytes(VCTL_SLOT - len(VCTL_MARK))):
            return None
        return data, slot
    except (OSError, KeyError, ValueError, UnicodeDecodeError):
        return None


def lnc_rel() -> str:
    """The distance (8 hex digits) from the exported launch function to the launch utility's own one, measured by
    the VCFG launcher in its own process and written to /data/bb_probe/lnc_rel. '' when it is not there or not
    a distance the launcher's search can produce: then nothing that needs it is sent. Also '' when its 'build=<n>'
    is not the number in /data/bb_probe/launcher_build: only the launcher installed now has measured it."""
    buf, bbuf = io.BytesIO(), io.BytesIO()
    ftp = _ftp()
    try:
        names = _names(ftp)
        if "lnc_rel" in names:
            ftp.retrbinary(f"RETR {DIR}/lnc_rel", buf.write)
        if "launcher_build" in names:
            ftp.retrbinary(f"RETR {DIR}/launcher_build", bbuf.write)
    finally:
        ftp.quit()
    m = re.search(rb"^rel=([0-9a-f]{8})\r?$", buf.getvalue(), re.M)
    b = re.search(rb"^build=([0-9]{1,19})\r?$", buf.getvalue(), re.M)
    lb = re.fullmatch(rb"([0-9]{1,19})\r?\n?", bbuf.getvalue())
    if not m or not b or not lb or int(b.group(1)) != int(lb.group(1)):
        return ""
    v = int(m.group(1), 16)
    return m.group(1).decode() if 0x82d < v < 0x305d and v % 16 == 0 else ""


NO_REL = ("no usable /data/bb_probe/lnc_rel: start any game ONCE from the VCFG launcher (2.37-auto4 or later) with "
          "Cross - the launcher measures the distance in its own process and writes it. Nothing was sent.")


def vctl(verb: str, title: str = "", arg: str = "") -> dict:
    """One vctl run. Returns {'code': 'VCTL-...' | 'NO-ANSWER' | 'NOT-SENT', 'value': int | None, 'text': the log}.
    Never repeated automatically: with NO-ANSWER the outcome is unknown."""
    import hashlib
    own_console()
    v = vctl_bin_verified()
    if v is None:
        print(f"{_v('VCTL_BIN')} is not the recorded build of the current {_v('VCTL_SRC').name} (or its command slot is not where "
              f"{_v('VCTL_REC').name} says, or not unique): run tools/vctl/build.ps1. Nothing was sent.")
        return {"code": "NOT-SENT", "value": None, "text": ""}
    base, slot = v
    req = secrets.token_hex(4)
    line = (" ".join(x for x in (req, verb, title, arg) if x) + "\n").encode("ascii")
    if len(line) > VCTL_SLOT - 1:
        print(f"the command is longer than the payload's slot ({len(line)} > {VCTL_SLOT - 1} bytes). Nothing was sent.")
        return {"code": "NOT-SENT", "value": None, "text": ""}
    # the command goes into the slot of the in-memory copy that was verified; exactly these bytes are sent
    payload = base[:slot] + line + bytes(VCTL_SLOT - len(line)) + base[slot + VCTL_SLOT:]
    print(f"vctl.bin sha256 {hashlib.sha256(base).hexdigest()} (the recorded build), command in its slot at {slot}")
    ftp = _ftp()
    try:
        if "vctl.txt" in _names(ftp):
            ftp.delete(f"{DIR}/vctl.txt")
    finally:
        ftp.quit()
    sent = False
    try:
        s = socket.create_connection((_v("HOST"), _v("BINLOADER_PORT")), timeout=10)
        try:
            s.sendall(payload)
            sent = True
        finally:
            s.close()
    except OSError as e:
        print("the BinLoader (9090) did not take the payload:", e)
    text, code, value = "", "NO-ANSWER", None
    if sent:
        for _ in range(15):
            time.sleep(1.0)
            buf = io.BytesIO()
            try:
                ftp = _ftp()
                try:
                    if "vctl.txt" in _names(ftp):
                        ftp.retrbinary(f"RETR {DIR}/vctl.txt", buf.write)
                finally:
                    ftp.quit()
            except ftplib.all_errors as e:      # the payload may have run: keep asking, the outcome is not 'refused'
                print("reading the answer:", e)
                continue
            text = buf.getvalue().decode("ascii", "replace")
            if f"\nEND {req}\n" in text:
                m = re.findall(r"^RESULT (VCTL-[A-Z-]+)(?: (0x[0-9a-f]{8}))?", text, re.M)
                if len(m) == 1:
                    code, value = m[0][0], (int(m[0][1], 16) if m[0][1] else None)
                break
    print(text.strip() or "no answer from vctl (no /data/bb_probe/vctl.txt)")
    if code == "NO-ANSWER" and text:
        print(f"this answer does not belong to request {req}: outcome unknown")
    return {"code": code, "value": value, "text": text}


def _uid() -> str:
    buf = io.BytesIO()
    ftp = _ftp()
    try:
        ftp.retrbinary("RETR /data/vcfg_launcher.log", buf.write)
    finally:
        ftp.quit()
    m = re.findall(rb"uid=(\d+)", buf.getvalue())
    return m[-1].decode() if m else ""


def sys_probe() -> int:
    r = vctl("probe")
    return 0 if r["code"] == "VCTL-PROBE-OK" else 3 if r["code"] == "NO-ANSWER" else 1


def sys_launch(title: str, wait_s: float = 45.0, state: dict = None) -> tuple:
    """(exit code, app id). The app id belongs to this launch: only it may be given to sys_kill by an unattended run.
    `state['app_id']` is set as soon as the launch answers - before the wait for the title - so a caller interrupted
    during the wait (Ctrl+C) still knows what it started and can close it."""
    st = status()
    if not awake(st):
        print("the console does not answer or is in rest mode:", st.get("state", "no answer"))
        return 1, 0
    if st.get("title"):
        print(f"an application is running ({st['title']}): nothing launched. Close it at the console first.")
        return 1, 0
    uid = _uid()
    if not uid:
        print("no 'uid=' in /data/vcfg_launcher.log: open the VCFG launcher once")
        return 1, 0
    rel = lnc_rel()
    if not rel:
        print(NO_REL)
        return 1, 0
    mark = live_mark()
    r = vctl("launch", title, f"{uid} {rel}")
    if r["code"] != "VCTL-LAUNCHED" or not r["value"] or r["value"] >= 0x80000000:
        if r["code"] == "NO-ANSWER":
            print("launch: outcome UNKNOWN. LOOK AT THE SCREEN; running:", status().get("title", "-"))
            return 3, 0
        print("launch refused:", r["code"], "| running:", status().get("title", "-"))
        return 1, 0
    if state is not None:
        state["app_id"] = r["value"]
    _OURS[title] = r["value"]
    shown = wait_title(title, wait_s)
    # the status names no title at all (27.11): the launch counts only when the running game's app id is this launch's
    # AND the plugin's live log names the title since the launch (a launch waiting behind a system dialog loads nothing)
    if not shown and not status().get("title") and title in live_since(mark) and running(title):
        print(f"launched {title}, app id {r['value']:08x}: the status names no title; confirmed by the app id and the live log")
        return 0, r["value"]
    if not shown:
        print(f"launch answered, but {title} is not the running title after {wait_s:.0f} s (running: "
              f"{status().get('title', '-')}). LOOK AT THE SCREEN: a system dialog may be open.")
        return 1, r["value"]
    print(f"launched {title}, app id {r['value']:08x}, running: {title}")
    return 0, r["value"]


def sys_kill(title: str, app_id: int = 0, wait_s: float = 20.0) -> int:
    """Close `title`. With app_id (from this run's launch) only that instance is closed. Without it the id is read
    while the console names the title before and after the reading; anything else in front is left alone."""
    st = status()
    if not st:
        print("the console does not answer")
        return 1
    if st.get("title", "") != title and (st.get("title") or not app_id):
        print(f"{title} is not the running title (running: {st.get('title') or '-'}): nothing closed")
        return 0 if not st.get("title") else 1
    # with this run's app id and no title named yet (a launch that is still starting, or waits behind a dialog) the
    # kill is still sent: vctl closes only that id, and the game must not open after the run has gone
    rel = lnc_rel()
    if not rel:
        print(NO_REL)
        return 1
    if not app_id:
        r = vctl("appid", title, rel)
        if r["code"] != "VCTL-APPID" or not r["value"] or r["value"] >= 0x80000000:
            print("no app id:", r["code"], "- nothing closed")
            return 3 if r["code"] == "NO-ANSWER" else 1
        if status().get("title", "") != title:
            print("the running title changed while the id was read: nothing closed")
            return 1
        app_id = r["value"]
    r = vctl("kill", title, f"{app_id:08x} {rel}")
    if r["code"] == "NO-ANSWER":
        print("kill: outcome UNKNOWN; running:", status().get("title", "-"))
        return 3
    if r["code"] == "VCTL-NOTRUNNING" and wait_title("", 3.0):
        print(f"{title} is not running: nothing to close")
        return 0
    if r["code"] != "VCTL-KILLED":
        print("kill refused:", r["code"], "| running:", status().get("title", "-"))
        return 1
    if not wait_title("", wait_s):
        print(f"kill answered, but the console still names a running title: {status().get('title', '-')}")
        return 1
    print(f"closed {title} (app id {app_id:08x}); nothing is running")
    return 0


REMOTE_OK = {"rec": "REMOTE: recording the pad", "stop": "REMOTE: recording stopped", "play": "REMOTE: playing ",
             "quit": "REMOTE: quit", "auto": "AUTOPILOT: start title=",
             "tap": "REMOTE: tap done", "ping": "REMOTE: stop (mode"}   # ping = a `stop` sent only to see the plugin answer


def remote_confirms(cmd: str, line: str) -> bool:
    if REMOTE_OK[cmd] not in line:
        return False
    return cmd not in ("stop",) or "(written" in line or "autopilot stopped" in line


STOP_FINAL = ("REMOTE: recording stopped", "REMOTE: stop (mode", "REMOTE: stop: autopilot stopped", "REMOTE: recording LOST",
              "REMOTE: route played to the end")


def remote_final(cmd: str, line: str) -> bool:
    if cmd == "auto":
        return "AUTOPILOT:" in line      # the autopilot's own line ends the wait; an unrelated REMOTE line does not
    if cmd == "tap":
        return "REMOTE: tap done" in line or "REMOTE: tap ignored" in line or "REMOTE: 'tap' ignored" in line
    if cmd == "ping":
        return "REMOTE: stop" in line or "REMOTE: unknown command" in line
    return cmd != "stop" or any(f in line for f in STOP_FINAL)


def remote(cmd: str, wait_s: float = 8.0, expect_title: str = "") -> int:
    own_console()
    st = status()
    if expect_title and not st.get("title") and running(expect_title, st):
        st["title"] = expect_title      # the status names nothing; the app id says it is the caller's game
    if not TITLE_RE.match(st.get("title", "")):
        print(f"{cmd}: no game is running (running: {st.get('title') or '-'}): nothing sent")
        return 1
    if expect_title and st["title"] != expect_title:
        print(f"{cmd}: the running title is {st['title']}, not {expect_title}: nothing sent")
        return 1
    live = klog_receiver_alive()
    mark = live_mark()
    base = probe_log() or None
    ftp = _ftp()
    try:
        _publish(ftp, "remote.txt", f"{'stop' if cmd == 'ping' else cmd} {st['title']}\n")
    finally:
        ftp.quit()
    read = False
    end = time.time() + wait_s
    while time.time() < end and not read:
        time.sleep(1.0)
        ftp = _ftp()
        try:
            read = "remote.txt" not in _names(ftp)
        finally:
            ftp.quit()
    if not read:
        gone = clear_commands()
        print(f"{cmd}: NOT read by the plugin (is a game with the plugin running?); removed: {gone or 'nothing'}")
        return 1
    if not live:
        print(f"{cmd}: read by the plugin; effect NOT confirmed (klog_live.py is not running)")
        return 1
    end = time.time() + (15.0 if cmd in ("stop", "auto", "tap") else 6.0)     # a stop may wait for a pad read before it writes
    probe = ""
    while True:
        last = time.time() >= end
        got = probe_new(base, force=last)
        probe = probe if got is None else got
        lines = [ln for ln in (live_since(mark) + "\n" + probe).splitlines() if ("REMOTE:" in ln or "AUTOPILOT: start" in ln)
                 and "is written as soon as" not in ln]
        if any(remote_confirms(cmd, ln) for ln in lines):
            ok = True
            break
        final = [ln for ln in lines if remote_final(cmd, ln)]
        if final or last:
            ok = False
            break
        time.sleep(0.5)
    shown = [ln for ln in lines if remote_final(cmd, ln)] or lines
    print(f"{cmd}:", "confirmed" if ok else "NOT confirmed", "|", (shown[-1] if shown else "no REMOTE line in the live log or probe.log"))
    if ok and cmd == "quit" and not wait_title("", 20.0):
        print("quit: the game is still the running title")
        return 1
    return 0 if ok else 1


def tap_cross(expect_title: str = "") -> int:
    """One Cross press (about 100 ms) in the running game: the plugin's `tap` command. 0 = the plugin confirmed the press
    is over, 1 = refused / not confirmed. Needs a dev build with the pad hook (the same as `auto`)."""
    return remote("tap", expect_title=expect_title)


SHOT_DONE_RE = re.compile(
    r"REMOTE:\s+shot done req=([0-9a-zA-Z_-]+)\s+saved=(\d+)\s+first=(\d+)\s+last=(\d+)"
)
SHOT_FAIL_RE = re.compile(
    r"REMOTE:\s+shot (refused|aborted|failed|cancelled|ignored)\s+req=([0-9a-zA-Z_-]+)"
)


def _ftp_get_bytes(ftp: ftplib.FTP, remote_path: str) -> bytes:
    buf = io.BytesIO()
    ftp.retrbinary(f"RETR {remote_path}", buf.write)
    return buf.getvalue()


def _download_and_verify_shot(title: str, req: str, first: int, last: int, out_dir: Path) -> tuple:
    """Download shot-{title}-{first..last}.{json,raw}, verify length + SHA-256, then delete from console ONLY on 100% pass.
    Returns (ok: bool, note: str, downloaded_names: list)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    remote_files = []
    ftp = _ftp()
    try:
        for idx in range(first, last + 1):
            jname = f"shot-{title}-{idx}.json"
            jraw = _ftp_get_bytes(ftp, f"{DIR}/{jname}")
            meta = json.loads(jraw.decode("utf-8"))
            if meta.get("title") != title or meta.get("req") != req or meta.get("index") != idx:
                return False, f"{jname}: metadata mismatch (title={meta.get('title')} req={meta.get('req')} idx={meta.get('index')})", []
            planes = meta.get("planes")
            if not isinstance(planes, dict) or not all(p in planes for p in ("a", "g", "b")):
                return False, f"{jname}: missing planes metadata", []
            for part in ("a", "g", "b"):
                pinfo = planes[part]
                exp_bytes = int(pinfo["bytes"])
                exp_sha = str(pinfo.get("sha256", ""))
                exp_crc = str(pinfo.get("crc32", ""))
                if exp_bytes <= 0 or (not exp_sha and not exp_crc):
                    return False, f"{jname}: invalid plane {part} size/checksum", []
                if exp_sha and not SHA256_RE.match(exp_sha):
                    return False, f"{jname}: invalid plane {part} sha256", []
                if exp_crc and not CRC32_RE.match(exp_crc):
                    return False, f"{jname}: invalid plane {part} crc32", []
                rname = f"shot-{title}-{idx}-{part}.raw"
                raw = _ftp_get_bytes(ftp, f"{DIR}/{rname}")
                if len(raw) != exp_bytes:
                    return False, f"{rname}: length mismatch ({len(raw)} != {exp_bytes})", []
                if exp_sha:
                    got_sha = hashlib.sha256(raw).hexdigest()
                    if got_sha != exp_sha:
                        return False, f"{rname}: sha256 mismatch ({got_sha[:12]} != {exp_sha[:12]})", []
                if exp_crc:
                    got_crc = f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"
                    if got_crc != exp_crc:
                        return False, f"{rname}: crc32 mismatch ({got_crc} != {exp_crc})", []
                tmp = out_dir / f"{rname}.part"
                tmp.write_bytes(raw)
                tmp.replace(out_dir / rname)
                remote_files.append(rname)
            jtmp = out_dir / f"{jname}.part"
            jtmp.write_bytes(jraw)
            jtmp.replace(out_dir / jname)
            remote_files.append(jname)
        # Every triple verified locally: now remove those exact files from the console.
        for name in remote_files:
            ftp.delete(f"{DIR}/{name}")
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            pass
    return True, f"{last - first + 1} triples verified and removed from console", remote_files


LAST_SHOT_REFUSAL = ""      # the plugin's "shot refused" reason of the last shot() call ("" when it was not refused)


def shot(k: int = 3, tier: bool = False, expect_title: str = "", out: Path = None,
         convert: bool = True, wait_read_s: float = 8.0) -> int:
    """Capture K (1..8) consecutive live generated frames, verify SHA-256 on download, remove remote files, convert to PNG."""
    global LAST_SHOT_REFUSAL
    LAST_SHOT_REFUSAL = ""
    if not (1 <= k <= 8):
        print("shot: K must be 1..8")
        return 2
    own_console()
    st = status()
    if expect_title and not st.get("title") and running(expect_title, st):
        st["title"] = expect_title      # the status names nothing; the app id says it is the caller's game
    title = st.get("title", "")
    if not TITLE_RE.match(title):
        print(f"shot: no game is running (running: {title or '-'}): nothing sent")
        return 1
    if expect_title and title != expect_title:
        print(f"shot: the running title is {title}, not {expect_title}: nothing sent")
        return 1
    if not klog_receiver_alive():
        print("shot: klog_live.py is not running (cannot confirm request outcome): nothing sent")
        return 1

    req = secrets.token_hex(4)
    cmd_line = f"shot {title} {k}{' tier' if tier else ''} req={req}\n"
    mark = live_mark()
    base = probe_log() or None
    ftp = _ftp()
    try:
        _publish(ftp, "remote.txt", cmd_line)
    finally:
        ftp.quit()

    read = False
    end = time.time() + wait_read_s
    while time.time() < end and not read:
        time.sleep(1.0)
        ftp = _ftp()
        try:
            read = "remote.txt" not in _names(ftp)
        finally:
            ftp.quit()
    if not read:
        gone = clear_commands()
        print(f"shot: NOT read by the plugin (is a dev build running?); removed: {gone or 'nothing'}")
        return 1

    budget_s = (25.0 if tier else 10.0) + 12.0 + 4.0 * k
    end = time.time() + budget_s
    done_match = None
    fail_line = ""
    probe = ""
    while True:
        last = time.time() >= end
        got = probe_new(base, force=last)
        probe = probe if got is None else got
        text = live_since(mark) + "\n" + probe
        for ln in text.splitlines():
            m = SHOT_DONE_RE.search(ln)
            if m and m.group(1) == req:
                done_match = (int(m.group(2)), int(m.group(3)), int(m.group(4)), ln)
                break
            fm = SHOT_FAIL_RE.search(ln)
            if fm and fm.group(2) == req:
                fail_line = ln
                break
        if done_match or fail_line:
            break
        if last:
            print(f"shot: outcome UNKNOWN (no answer for req={req} in {budget_s:.0f} s): not repeated")
            return 3
        time.sleep(0.5)

    if fail_line:
        rm = re.search(r"shot refused req=\S+:\s*(.*)", fail_line)
        LAST_SHOT_REFUSAL = rm.group(1).strip() if rm else ""
        print("shot FAILED:", fail_line.strip())
        return 1

    saved, first, last, done_ln = done_match
    if saved <= 0 or last < first or (last - first + 1) != saved:
        print(f"shot FAILED: invalid range saved={saved} first={first} last={last} | {done_ln.strip()}")
        return 1

    out_dir = out if out is not None else (_v("SHOT_ROOT") / f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{title}")
    ok, note, _ = _download_and_verify_shot(title, req, first, last, out_dir)
    if not ok:
        print(f"shot download/verify FAILED (console files kept): {note}")
        return 1
    print(f"shot OK req={req}: {note} -> {out_dir}")
    if convert:
        import shot_convert
        shot_convert.convert_path(out_dir)
    return 0


def _parse_shot_cli(args: list):
    k = 3
    tier = False
    out = None
    convert = True
    got_k = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "tier":
            if tier:
                return None
            tier = True
        elif tok == "--no-convert":
            convert = False
        elif tok == "--out":
            if i + 1 >= len(args):
                return None
            out = Path(args[i + 1])
            i += 1
        elif tok.isdigit() and not got_k:
            k = int(tok)
            if not (1 <= k <= 8):
                return None
            got_k = True
        else:
            return None
        i += 1
    return k, tier, out, convert


def main() -> int:
    a = sys.argv[1:]
    try:
        if a[:1] == ["status"] and len(a) == 1:
            st = status()
            print("console:", st.get("state", "no answer"), "| running:", st.get("title", "-"))
            return 0 if st else 1
        if a[:2] == ["sys", "probe"] and len(a) == 2:
            return sys_probe()
        if a[:1] == ["sys"] and len(a) == 3 and a[1] in ("appid", "kill", "launch"):
            if not TITLE_RE.match(a[2]):
                print("a title id is CUSA and five digits")
                return 2
            if a[1] == "appid":
                rel = lnc_rel()
                if not rel:
                    print(NO_REL)
                    return 1
                r = vctl("appid", a[2], rel)
                print("running:", status().get("title", "-"), "(the id is of the running big app, whatever it is)")
                return 0 if r["code"] == "VCTL-APPID" else 3 if r["code"] == "NO-ANSWER" else 1
            if a[1] == "kill":
                return sys_kill(a[2])
            return sys_launch(a[2])[0]
        if a[:1] in (["rec"], ["stop"], ["play"], ["quit"], ["auto"]) and len(a) == 1:
            return remote(a[0])
        if a == ["tap"]:
            return tap_cross()
        if a[:1] == ["shot"]:
            parsed = _parse_shot_cli(a[1:])
            if parsed is None:
                print("usage: ps4ctl.py shot [K (1..8)] [tier] [--out DIR] [--no-convert]")
                return 2
            k, tier, out, convert = parsed
            return shot(k=k, tier=tier, out=out, convert=convert)
        if a[:1] == ["route"] and len(a) == 2 and TITLE_RE.match(a[1]):
            _v("ROUTES").mkdir(parents=True, exist_ok=True)
            buf = io.BytesIO()
            ftp = _ftp()
            try:
                ftp.retrbinary(f"RETR {DIR}/route-{a[1]}.bin", buf.write)
            finally:
                ftp.quit()
            p = _v("ROUTES") / f"route-{a[1]}.bin"
            p.write_bytes(buf.getvalue())
            print("saved", p, len(buf.getvalue()), "bytes")
            return 0
    except Busy as e:
        print(e)
        return 1
    except ftplib.all_errors as e:
        print("FTP / network error, the command's outcome is not confirmed:", e)
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
