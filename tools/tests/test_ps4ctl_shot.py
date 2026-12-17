#!/usr/bin/env python3
"""PC-side tests for tools/shot/ps4ctl.py and tools/shot/run_cycle.py against a local console model (no network, no console).

Covers:
  1. ps4ctl.shot(): request-number matching (ignores old/foreign req), SHA-256 verified download, remote deletion ONLY
     after verification, PNG + 3-up strip + heat map output.
  2. SHA-256 corruption during FTP download -> exit 1, console files are NOT removed.
  3. Shot refused / aborted by plugin -> exit 1.
  4. Unknown outcome (timeout, no log line matching req) -> exit 3 (not retried).
  5. Wrong running title / no klog receiver / invalid K -> exit 1 or 2, nothing sent.
  6. One-owner local mutex refuses a second controller.
  7. run_cycle.py --play-after 10 --shot-at 5,15 --shot-count 2 --shot-tier: triggers both shots at the right
     replay offsets, saves into separate run subdirectories, verifies run.json steps, closes the game cleanly.
"""
import ftplib
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import types
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
sys.path.insert(0, str(ROOT / "tools" / "shot"))

import ps4ctl       # noqa: E402
import run_cycle    # noqa: E402
import shot_convert  # noqa: E402


class Clock:
    def __init__(self):
        import time as real
        self.t = real.time()

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s
        C.tick()

    def strftime(self, fmt, *a):
        import time as real
        return real.strftime(fmt, *a) if a else real.strftime(fmt, real.localtime(self.t))


def make_small_shot_files(title: str, req: str, idx: int, w: int = 128, h: int = 64, use_crc32: bool = True):
    """Build valid tiled raw planes + JSON with real CRC-32 (or legacy SHA-256) checksums."""
    yy = np.arange(h, dtype=np.uint32)[:, None]
    xx = np.arange(w, dtype=np.uint32)[None, :]
    base_u32 = ((xx * 2) | ((yy * 4) << 8) | (np.uint32(0xFF) << 24)).astype("<u4")
    a_u32 = np.roll(base_u32, idx * 4, axis=1)
    g_u32 = np.roll(base_u32, idx * 4 + 2, axis=1)
    b_u32 = np.roll(base_u32, idx * 4 + 4, axis=1)
    a_raw = shot_convert.tile_u32(a_u32, w, 1, 8)
    g_raw = shot_convert.tile_u32(g_u32, w, 0, 10)
    b_raw = shot_convert.tile_u32(b_u32, w, 0, 10)
    ck = (lambda b: {"crc32": f"{zlib.crc32(b) & 0xFFFFFFFF:08x}"}) if use_crc32 else (lambda b: {"sha256": hashlib.sha256(b).hexdigest()})
    meta = {
        "schema": 1, "title": title, "req": req, "index": idx, "seq": 200 + idx,
        "format": 0x80002200, "dfmt": 10, "width": w, "height": h, "pitch": w,
        "tiling_mode": 0, "tile_idx": 10, "out_pass": "pc_out", "gov_tier": 1,
        "pcmode": 1, "mvmode": 1, "shadow": 0, "cold": 0,
        "planes": {
            "a": {"width": w, "height": h, "pitch": w, "tiling_mode": 1, "tile_idx": 8, "layout": "rgba",
                  "bytes": len(a_raw), **ck(a_raw)},
            "g": {"width": w, "height": h, "pitch": w, "tiling_mode": 0, "tile_idx": 10, "layout": "rgba",
                  "bytes": len(g_raw), **ck(g_raw)},
            "b": {"width": w, "height": h, "pitch": w, "tiling_mode": 0, "tile_idx": 10, "layout": "rgba",
                  "bytes": len(b_raw), **ck(b_raw)},
        },
    }
    return {
        f"shot-{title}-{idx}-a.raw": a_raw,
        f"shot-{title}-{idx}-g.raw": g_raw,
        f"shot-{title}-{idx}-b.raw": b_raw,
        f"shot-{title}-{idx}.json": json.dumps(meta).encode("utf-8"),
    }


class Console:
    def reset(self):
        self.files = {"vcfg_launcher.log": b"x uid=338610117\n", "lnc_rel": b"rel=000012b0\nbuild=1795000000\n",
                      "launcher_build": b"1795000000\n", "probe.log": b"ok\n"}
        self.title, self.app_id, self.next_id = "", 0, 0x60000100
        self.shot_mode = "ok"        # "ok", "refuse", "timeout", "corrupt"
        self.shot_next_n = 0
        self.shot_times = []
        self.log = []
        self.later = []
        self.ticks = 0
        self.sink = "live"           # "live", "probe" (the live klog gets nothing, as on some consoles) or "none"
        self.gameplay_after_auto = False
        self.on_launch = []          # plugin lines the launched game writes, one per tick
        self.answer_stop = False     # a `stop` with nothing to stop is answered (the dev plugin is there)

    def live(self, line: str):
        if self.sink == "probe":
            self.files["probe.log"] = self.files.get("probe.log", b"") + line.encode() + b"\n"
        elif self.sink == "live" and LIVE_FILE is not None:
            with open(LIVE_FILE, "ab") as f:
                f.write(b"00:00:00.000 " + line.encode() + b"\n")

    def tick(self):
        self.ticks += 1
        for due, ln in [x for x in self.later if x[0] <= self.ticks]:
            self.live(ln)
        self.later = [x for x in self.later if x[0] > self.ticks]
        if "remote.txt" in self.files and self.title.startswith("CUSA"):
            raw = self.files.pop("remote.txt").decode("ascii").strip()
            toks = raw.split()
            cmd = toks[0]
            assert toks[1] == self.title, toks
            self.log.append(raw)
            if cmd == "play":
                self.live("REMOTE: playing route: 5 events, 900 ms")
                self.later.append((self.ticks + 1, "REMOTE: route played to the end (5 events, 900 ms, ended by a pad read): the real pad again"))
                self.later.append((self.ticks + 1, "REMOTE: 2 game-state markers passed: the route waited 0 ms for the game in all, jumped 0 ms in all"))
            elif cmd == "auto":
                self.live(f"AUTOPILOT: start title={self.title}")
                if self.gameplay_after_auto:
                    self.later.append((self.ticks + 2, "AUTOPILOT: gameplay t=5 class=3"))
            elif cmd == "stop" and self.answer_stop:
                self.live("REMOTE: stop (mode was 0)")
            elif cmd == "tap":
                self.live(f"REMOTE: tap started (Cross, 100 ms)")
                self.later.append((self.ticks + 1, "REMOTE: tap done"))
            elif cmd == "shot":
                k = int(toks[2]) if len(toks) >= 3 and toks[2].isdigit() else 3
                req = next((t[4:] for t in toks if t.startswith("req=")), "none")
                self.shot_times.append((clock.time(), raw))
                if self.shot_mode == "refuse":
                    self.live(f"REMOTE: shot refused req={req}: insufficient memory (need 72 MB, dm_free 10 MB, flex_free 23 MB, headroom 64 MB)")
                elif self.shot_mode == "timeout":
                    # Emit a foreign req answer to verify it is ignored
                    self.live("REMOTE: shot done req=foreign99 saved=1 first=0 last=0 trigger=immediate tier=0 dir=/data/bb_probe")
                else:
                    first = self.shot_next_n
                    last = first + k - 1
                    self.shot_next_n = last + 1
                    for idx in range(first, last + 1):
                        self.files.update(make_small_shot_files(self.title, req, idx))
                    if self.shot_mode == "corrupt":
                        fn = f"shot-{self.title}-{first}-g.raw"
                        b = bytearray(self.files[fn])
                        b[0] ^= 0xFF
                        self.files[fn] = bytes(b)
                    self.live(f"REMOTE: shot done req={req} saved={k} first={first} last={last} trigger=tier tier=1 dir=/data/bb_probe")

    def run_payload(self, b: bytes):
        line = b[BIN_SLOT:BIN_SLOT + 128]
        raw = line[:line.index(b"\0")].decode().strip().split(" ")
        req = raw[0]
        out = [f"req {req}"]
        if raw[1:2] == ["launch"]:
            self.next_id += 0x200
            self.app_id = self.next_id
            self.title = raw[2]
            self.later += [(self.ticks + i + 1, ln) for i, ln in enumerate(self.on_launch)]
            out.append(f"RESULT VCTL-LAUNCHED 0x{self.app_id:08x}")
        elif raw[1:2] == ["kill"]:
            self.title, self.app_id = "", 0
            out.append("RESULT VCTL-KILLED")
        else:
            out.append("RESULT VCTL-PROBE-OK")
        out.append(f"END {req}")
        self.files["vctl.txt"] = ("\n".join(out) + "\n").encode()


C = Console()
LIVE_FILE = None


class FakeFTP:
    def nlst(self, d):
        return [f"{d}/{n}" for n in C.files if n != "vcfg_launcher.log"]

    def delete(self, p):
        del C.files[p.rsplit("/", 1)[-1]]

    def storbinary(self, cmd, f):
        C.files[cmd.rsplit("/", 1)[-1]] = f.read()

    def rename(self, a, b):
        C.files[b.rsplit("/", 1)[-1]] = C.files.pop(a.rsplit("/", 1)[-1])

    def retrbinary(self, cmd, cb):
        n = cmd.rsplit("/", 1)[-1]
        if n not in C.files:
            raise ftplib.error_perm("550 no file")
        cb(C.files[n])

    def quit(self):
        pass


class FakeSock:
    def sendall(self, b):
        C.run_payload(b)

    def close(self):
        pass


clock = Clock()
ps4ctl.time = clock
run_cycle.time = clock
ps4ctl._ftp = FakeFTP
ps4ctl.status = lambda: {"state": "HTTP/1.1 200 Ok", "code": "200", **({"title": C.title} if C.title else {})}

VDIR = Path(tempfile.mkdtemp(prefix="ps4ctl-shot-vctl-"))
BIN_SLOT = 512
BIN_BYTES = bytes((i * 5 + 1) % 251 for i in range(BIN_SLOT)) + ps4ctl.VCTL_MARK + bytes(128 - len(ps4ctl.VCTL_MARK)) + b"\x90" * 128
(VDIR / "vctl.c").write_bytes(b"/* fake */\n")
(VDIR / "vctl.bin").write_bytes(BIN_BYTES)
(VDIR / "BUILD.sha256").write_text(
    f"{hashlib.sha256((VDIR / 'vctl.c').read_bytes()).hexdigest()}  vctl.c\n"
    f"{hashlib.sha256(BIN_BYTES).hexdigest()}  vctl.bin\n{BIN_SLOT}  slot\n",
    encoding="ascii",
)
ps4ctl.VCTL_SRC, ps4ctl.VCTL_BIN, ps4ctl.VCTL_REC = VDIR / "vctl.c", VDIR / "vctl.bin", VDIR / "BUILD.sha256"

# Test 6: real one-owner local lock before stubbing socket
real_owner_port = ps4ctl.OWNER_PORT
ps4ctl.OWNER_PORT = 43222
ps4ctl._owner = None
ps4ctl.own_console()
try:
    s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s2.bind(("127.0.0.1", 43222))
        raise AssertionError("second owner bound the same port")
    except OSError:
        pass
    finally:
        s2.close()
finally:
    ps4ctl._owner.close()
    ps4ctl._owner = None
    ps4ctl.OWNER_PORT = real_owner_port

ps4ctl.socket = types.SimpleNamespace(create_connection=lambda addr, timeout=0: FakeSock())
ps4ctl.own_console = lambda: None
alive = [True]
ps4ctl.klog_receiver_alive = lambda: alive[0]

tmp = Path(tempfile.mkdtemp(prefix="ps4ctl-shot-test-"))
ps4ctl.LIVE = tmp
ps4ctl.HOST, ps4ctl.BINLOADER_PORT = "127.0.0.1", 9021
LIVE_FILE = tmp / f"vcfg-{clock.strftime('%Y%m%d')}.log"
LIVE_FILE.write_bytes(b"00:00:00.000 REMOTE: shot done req=oldold00 saved=3 first=0 last=2 trigger=immediate tier=0 dir=/data/bb_probe\n")
T = "CUSA08519"

# 1. Clean shot: downloads, verifies SHA-256, deletes console files, writes PNGs + strips + heatmaps
C.reset(); C.title = T
out1 = tmp / "shot1"
assert ps4ctl.shot(k=3, tier=True, out=out1) == 0
assert not any(n.startswith("shot-") for n in C.files), "verified shot files were not removed from console"
for idx in range(3):
    assert (out1 / f"shot-{T}-{idx}.json").exists()
    assert (out1 / "png" / f"shot-{T}-{idx}-strip.png").exists()
    assert (out1 / "png" / f"shot-{T}-{idx}-heat.png").exists()

# 2. Corrupted download -> exit 1 AND console files kept
C.reset(); C.title = T; C.shot_mode = "corrupt"
out2 = tmp / "shot2"
assert ps4ctl.shot(k=2, out=out2) == 1
assert f"shot-{T}-0-g.raw" in C.files, "corrupted shot files were deleted from console!"

# 3. Refused shot -> exit 1
C.reset(); C.title = T; C.shot_mode = "refuse"
assert ps4ctl.shot(k=3, out=tmp / "shot3") == 1

# 4. Unknown outcome (only foreign req answered) -> exit 3
C.reset(); C.title = T; C.shot_mode = "timeout"
assert ps4ctl.shot(k=1, out=tmp / "shot4") == 3

# 5. Wrong title / no klog / invalid K
C.reset(); C.title = "CUSA00207"
assert ps4ctl.shot(k=3, expect_title=T, out=tmp / "shot5") == 1
C.title = T; alive[0] = False
assert ps4ctl.shot(k=3, out=tmp / "shot5b") == 1
alive[0] = True
assert ps4ctl.shot(k=9, out=tmp / "shot5c") == 2
assert ps4ctl._parse_shot_cli(["3", "tier"]) == (3, True, None, True)
assert ps4ctl._parse_shot_cli(["tier"]) == (3, True, None, True)
assert ps4ctl._parse_shot_cli(["9"]) is None

# 1b. Silent live klog: remote() and shot() are confirmed by the new lines of probe.log
real_probe_log = ps4ctl.probe_log
C.reset(); C.title = T; C.sink = "probe"
assert ps4ctl.remote("auto", expect_title=T) == 0
assert ps4ctl.shot(k=1, out=tmp / "shot1b") == 0 and (tmp / "shot1b" / f"shot-{T}-0.json").exists()
C.reset(); C.title = T; C.sink = "none"; C.files["probe.log"] = f"AUTOPILOT: start title={T}\n".encode()
assert ps4ctl.remote("auto", expect_title=T) == 1       # a line probe.log had before the command does not count
C.files["probe.log"] += f"REMOTE: shot done req=oldold01 saved=1 first=0 last=0 trigger=immediate tier=0 dir=/data/bb_probe\n".encode()
assert ps4ctl.shot(k=1, out=tmp / "shot1c") == 3

# a single Cross tap: the plugin's own `tap` command, confirmed by its `tap done` line
C.reset(); C.title = T
assert ps4ctl.tap_cross(T) == 0 and C.log == [f"tap {T}"], C.log

# 7. run_cycle.py --play-after 10 --shot-at 5,15 --shot-count 2 --shot-tier
C.reset()
run_out = tmp / "cycle1"
sys.argv = ["run_cycle.py", T, "--seconds", "40", "--play-after", "10",
            "--shot-at", "5,15", "--shot-count", "2", "--shot-tier", "--out", str(run_out)]
rc = run_cycle.main()
j = json.loads((run_out / "run.json").read_text(encoding="utf-8"))
steps = {s["step"]: s["ok"] for s in j["steps"]}
assert rc == 0 and all(steps.values()), (rc, steps)
assert steps.get("shot #1 at +5s") is True and steps.get("shot #2 at +15s") is True
assert len(C.shot_times) == 2 and "tier" in C.shot_times[0][1] and "2" in C.shot_times[0][1]
assert (run_out / "shot_00_t5s" / "png" / f"shot-{T}-0-strip.png").exists()
assert (run_out / "shot_01_t15s" / "png" / f"shot-{T}-2-strip.png").exists()
assert not any(n.startswith("shot-") for n in C.files)
assert C.title == ""

# the state gate (l3/state.py) has its own tests (l3/test_state.py); here the drive path is the subject
GATE_CALLS = []
run_cycle.state_gate = lambda a, mark, kmark, pb, journal, step: GATE_CALLS.append(a.title) or journal.update(state={"state": "menu"}) or True

# 8. --drive auto: pad_hook flag, launcher_build check, dev + PADHOOK lines from live log or probe.log
def drive_run(tag, probe_script, files=None, seconds=20, stop_ok=False):
    C.reset()
    C.answer_stop = stop_ok
    C.files.update(files or {})
    C.later.append((2, "BOOT: some other plugin line"))
    calls = []

    def probe_stub():
        calls.append(clock.time())
        return probe_script(len(calls))
    ps4ctl.probe_log = probe_stub
    out = tmp / tag
    sys.argv = ["run_cycle.py", T, "--seconds", str(seconds), "--drive", "auto", "--routes-dir", str(tmp / "noroutes"),
                "--after-gameplay", "0", "--out", str(out)]
    rc = run_cycle.main()
    return rc, json.loads((out / "run.json").read_text(encoding="utf-8")), calls


PH = "PADHOOK: hooked scePadReadState (aa bb): the game's pad reads pass through the plugin (delete /data/bb_probe/pad_hook to turn off); first bytes were ReadState aa Read bb\n"
STALE = f"REMOTE: dev build, remote control on for {T}\n" + PH
NEW = f"REMOTE: dev build, remote control on for {T}\n"
script = lambda n: STALE if n == 1 else STALE + NEW + (PH if n >= 3 else "")
rc, j, calls = drive_run("drive_ok", script)
st = {x["step"]: x for x in j["steps"]}
assert rc == 0 and j["pad_hook"] == "created" and "no_gameplay" not in j, (rc, j)
assert "probe.log" in st["dev build line"]["note"] and st["autopilot started"]["ok"], st
assert C.log and C.log[0] == f"auto {T}" and "pad_hook" not in C.files, (C.log, C.files.keys())
assert sum(b - a < 5.0 for a, b in zip(calls[1:], calls[2:])) <= 1, calls    # one: remote()'s base read right before `auto`
assert st["pad hook flag removed"]["ok"]

rc, j, _ = drive_run("drive_nohook", lambda n: STALE if n == 1 else STALE + NEW)
assert rc == 0 and j["no_gameplay"] == "pad hook not installed" and C.log == [], (rc, j, C.log)
assert "pad_hook" not in C.files and C.title == ""

rc, j, _ = drive_run("drive_stale", lambda n: STALE, seconds=200)
assert rc == 1 and not {x["step"]: x["ok"] for x in j["steps"]}["dev build line"], j

rc, j, _ = drive_run("drive_there", lambda n: STALE if n == 1 else STALE + NEW + PH, files={"pad_hook": b""})
assert rc == 0 and j["pad_hook"] == "already there" and "pad_hook" in C.files
assert "pad hook flag removed" not in {x["step"] for x in j["steps"]}

C.reset(); C.files.pop("launcher_build")
ps4ctl.probe_log = lambda: ""
sys.argv = ["run_cycle.py", T, "--seconds", "20", "--drive", "auto", "--routes-dir", str(tmp / "noroutes"), "--out", str(tmp / "drive_nolb")]
assert run_cycle.main() == 1
j = json.loads((tmp / "drive_nolb" / "run.json").read_text(encoding="utf-8"))
assert "launcher_build" in j["steps"][-1]["note"] and not j["steps"][-1]["ok"] and C.title == "" and "pad_hook" not in C.files

assert ps4ctl.has_line(NEW, run_cycle.DEV_LINE, T) and not ps4ctl.has_line(NEW, run_cycle.DEV_LINE, T + "9")
assert not ps4ctl.has_line(NEW, run_cycle.DEV_LINE, "CUSA00000")

rc, j, calls = drive_run("drive_nobase", lambda n: "" if n == 1 else STALE, seconds=200)
st = {x["step"]: x for x in j["steps"]}
assert rc == 1 and not st["dev build line"]["ok"] and "pad_hook" not in C.files, (rc, j, calls)
assert C.log == [f"stop {T}"], C.log      # the lost line was probed once (a `stop`), not trusted

# the `REMOTE: dev build` line was lost by the plugin's queue but the dev plugin answers a stop probe: the run goes on
rc, j, calls = drive_run("drive_lostline", lambda n: "BOOT: x\n" + (PH if n >= 3 else ""), seconds=200, stop_ok=True)
st = {x["step"]: x for x in j["steps"]}
assert st["dev build line"]["ok"] and "stop probe" in st["dev build line"]["note"], st
assert st["autopilot started"]["ok"] and C.log[:2] == [f"stop {T}", f"auto {T}"], (C.log, st)

# 9. Silent live klog: dev/PADHOOK lines, the autopilot confirmation, gameplay and the shots all come from probe.log
C.reset(); C.sink = "probe"; C.gameplay_after_auto = True
C.on_launch = [NEW.strip(), PH.strip()]
ps4ctl.probe_log = real_probe_log
out9 = tmp / "drive_probe"
sys.argv = ["run_cycle.py", T, "--seconds", "60", "--drive", "auto", "--routes-dir", str(tmp / "noroutes"),
            "--after-gameplay", "0", "--out", str(out9)]
rc = run_cycle.main()
j = json.loads((out9 / "run.json").read_text(encoding="utf-8"))
st = {x["step"]: x for x in j["steps"]}
assert st["autopilot started"]["ok"] and j["drive"]["outcome"] == "gameplay", (rc, j)
shots9 = json.loads((out9 / "shots.json").read_text(encoding="utf-8"))
assert shots9 and all(x["rc"] == 0 for x in shots9), shots9

def drive_raise(tag, exc, patch):
    C.reset()
    ps4ctl.probe_log = lambda: ""
    old = getattr(*patch[:2])
    setattr(patch[0], patch[1], patch[2](exc))
    sys.argv = ["run_cycle.py", T, "--seconds", "20", "--drive", "auto", "--routes-dir", str(tmp / "noroutes"), "--out", str(tmp / tag)]
    try:
        rc = run_cycle.main()
    finally:
        setattr(patch[0], patch[1], old)
    return rc, json.loads((tmp / tag / "run.json").read_text(encoding="utf-8"))

def raiser(exc):
    def f(*a, **k):
        raise exc
    return f

rc, j = drive_raise("drive_ctrlc", KeyboardInterrupt(), (ps4ctl, "live_mark", raiser))
assert rc == 1 and "pad_hook" not in C.files and C.title == "", (rc, j, C.files.keys())
assert "interrupted" in [x["step"] for x in j["steps"]] and "pad hook flag removed" in [x["step"] for x in j["steps"]]

rc, j = drive_raise("drive_busy", ps4ctl.Busy("busy"), (run_cycle, "remove_pad_hook", raiser))
rm = [x for x in j["steps"] if x["step"] == "pad hook flag removed"]
assert rc == 1 and rm and not rm[0]["ok"] and C.title == "", (rc, j)

print("test_ps4ctl_shot: all 7 suites (req, sha256, corrupt-keep, refuse, timeout-3, owner-lock, run_cycle --shot-at) + probe.log confirmation (remote, shot, drive gameplay) + drive auto pad_hook/probe.log cases: OK")
