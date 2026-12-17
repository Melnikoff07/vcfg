#!/usr/bin/env python3
"""L2 emulator-exit verdict and per-job container limits (beta21 review M1, L7).

run_game.sh: the run time comes from inside the container (user/l2-run-ms, written around `timeout`), not the host
wall time with docker start and teardown; a container with State.OOMKilled=true is BAD whatever the exit code, and so
is one whose OOMKilled cannot be read (anything but "false"); a 137 after the stop signal plus the 15 s kill grace without the stop assert is ok only with --stop-hang-ok. The container
is kept (no --rm) until OOMKilled is read, then removed; it is named vcfg-l2-<title>-<pid>, so the EXIT trap removes it
also when run_game.sh is stopped during docker run. The run time uses the monotonic /proc/uptime, not date +%s%N.
Checked with a fake `docker` on PATH.
run_jobs.py: "l2"."memory" sets the limits when DOCKER_LIMITS is unset, a lower DOCKER_LIMITS memory is SKIP;
"l2"."stop_hang_ok" becomes --stop-hang-ok, set only on the cusa03173-classic-* jobs.
"""
import json
import os
import pathlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
L2 = ROOT / "tools" / "pipeline" / "l2"
RUN_GAME = (L2 / "run_game.sh").read_text(encoding="utf-8")

FAKE_DOCKER = r"""#!/bin/bash
# fake docker for test_l2_stop_verdict.py: run writes user/l2-start and user/l2-run-ms, inspect prints FAKE_OOM
echo "$*" >> "$FAKE_CALLS"
case "$1" in
  run)
    shift; user=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --name) echo "$2" > "$FAKE_CALLS.name"; shift 2;;
        -v) case "$2" in *:/work/user) user=${2%:/work/user};; esac; shift 2;;
        *) shift;;
      esac
    done
    mkdir -p "$user/log"
    : > "$user/l2-start"
    if [ -n "${FAKE_HANG:-}" ]; then echo started > "$FAKE_HANG"; sleep 30; fi
    if [ -n "$FAKE_LOG" ]; then echo "$FAKE_LOG" > "$user/log/shad_log.txt"; fi
    if [ -n "${FAKE_BOOT:-}" ]; then
      # the plugin's stage log, last written FAKE_BOOT_AT s after the start marker
      mkdir -p "$user/data/bb_probe"; printf '%b' "$FAKE_BOOT" > "$user/data/bb_probe/boot-CUSA00000.txt"
      touch -d "@$(( $(stat -c %Y "$user/l2-start") + FAKE_BOOT_AT ))" "$user/data/bb_probe/boot-CUSA00000.txt"
    fi
    if [ "$FAKE_MS" != none ]; then echo "$FAKE_RC $FAKE_MS" > "$user/l2-run-ms"; fi
    exit "$FAKE_RC";;
  inspect) if [ "$FAKE_OOM" = fail ]; then echo "Error: No such object" >&2; exit 1; fi; echo "$FAKE_OOM";;
  rm) exit 0;;
esac
"""


LIMITS = "--cpus 1 --memory 2g --memory-swap=2g"   # both forms: --x VALUE and --x=VALUE


class RunGameVerdict(unittest.TestCase):
    def setUp(self) -> None:
        if not (shutil.which("bash") and shutil.which("git")):
            self.skipTest("needs bash and git")
        if not (ROOT / ".git").exists():
            self.skipTest("run_game.sh needs the git work tree")
        if not os.path.exists("/proc/meminfo"):
            self.skipTest("run_game.sh reads /proc/meminfo: Linux host only")
        with open("/proc/meminfo", encoding="utf-8") as f:
            avail = next((int(x.split()[1]) for x in f if x.startswith("MemAvailable")), 0)
        if avail < 4 * 1048576:
            self.skipTest("run_game.sh stops below 4 GB available RAM")
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        fake = self.tmp / "bin" / "docker"
        fake.write_text(FAKE_DOCKER, encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        (self.tmp / "game").mkdir()
        (self.tmp / "game" / "eboot.bin").write_bytes(b"")
        self.n = 0

    def run_game(self, rc: int, ms: str, oom: str = "false", log: str = "", hang_ok: bool = False,
                 boot: str = "", boot_at: int = 0) -> tuple[int, str]:
        self.n += 1
        out = self.tmp / f"out{self.n}"
        calls = self.tmp / f"calls{self.n}"
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_RC": str(rc), "FAKE_MS": ms,
               "FAKE_OOM": oom, "FAKE_LOG": log, "FAKE_CALLS": str(calls), "FAKE_BOOT": boot, "FAKE_BOOT_AT": str(boot_at)}
        env["DOCKER_LIMITS"] = LIMITS   # 2g: the RAM check needs only its 4 GB floor
        args = ["bash", str(L2 / "run_game.sh"), "--title", "CUSA00000", "--game", str(self.tmp / "game"),
                "--seconds", "60", "--out", str(out)] + (["--stop-hang-ok"] if hang_ok else [])
        r = subprocess.run(args, env=env, capture_output=True, text=True, timeout=60)
        verdict = (out / "emulator-exit").read_text(encoding="utf-8").strip()
        c = calls.read_text(encoding="utf-8").splitlines()
        name = pathlib.Path(f"{calls}.name").read_text(encoding="utf-8").strip()
        self.assertRegex(name, r"^vcfg-l2-CUSA00000-[0-9]+$")
        self.assertTrue(c[0].startswith(f"run --init --name {name} "), c[0])
        self.assertNotIn("--rm", c[0])
        i_inspect = c.index(f"inspect -f {{{{.State.OOMKilled}}}} {name}")
        self.assertIn(f"rm -f {name}", c[i_inspect + 1:])          # removed after inspect
        self.assertEqual(c[-1], f"rm -f {name}", c)                 # and again by the EXIT trap
        self.assertIn(" --cpus 1 --memory 2g --memory-swap=2g ", c[0])
        return r.returncode, verdict

    def test_killed_runner_removes_container(self) -> None:
        # run_game.sh stopped (SIGTERM) while docker run is still running: the EXIT trap removes the named container
        out, calls, hang = self.tmp / "outk", self.tmp / "callsk", self.tmp / "hang"
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_RC": "0", "FAKE_MS": "1",
               "FAKE_OOM": "false", "FAKE_LOG": "", "FAKE_CALLS": str(calls), "FAKE_HANG": str(hang)}
        env["DOCKER_LIMITS"] = LIMITS   # 2g: the RAM check needs only its 4 GB floor
        p = subprocess.Popen(["bash", str(L2 / "run_game.sh"), "--title", "CUSA00000", "--game", str(self.tmp / "game"),
                              "--seconds", "60", "--out", str(out)], env=env, stdout=subprocess.DEVNULL,
                             start_new_session=True)
        try:
            for _ in range(200):
                if hang.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(hang.exists(), "fake docker run did not start")
            p.terminate()
            p.wait(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
            try:
                os.killpg(p.pid, signal.SIGKILL)   # the fake docker's sleep, left behind in the session
            except ProcessLookupError:
                pass
        name = pathlib.Path(f"{calls}.name").read_text(encoding="utf-8").strip()
        self.assertIn(f"rm -f {name}", calls.read_text(encoding="utf-8").splitlines())

    def test_verdicts(self) -> None:
        assert_line = "vk_swapchain.cpp:227 assert"
        rc, v = self.run_game(124, "60010")
        self.assertEqual((rc, v), (0, "124 ok: stopped at --seconds"))
        rc, v = self.run_game(137, "61200", log=assert_line)
        self.assertEqual(rc, 0, v)
        self.assertIn("ok: killed after the known vk_swapchain.cpp:227", v)
        # stop hang (60 s + 15 s grace, no assert): BAD by default, ok only with --stop-hang-ok
        rc, v = self.run_game(137, "75020")
        self.assertEqual(rc, 4, v)
        self.assertIn("BAD: killed after 75.020s without the known stop assert", v)
        rc, v = self.run_game(137, "75020", hang_ok=True, boot=HANG_AT_STOP, boot_at=71)
        self.assertEqual(rc, 0, v)
        self.assertIn("ok: hung at the stop signal", v)
        # a kill before the grace ran out (crash, OOM of a child): BAD even with --stop-hang-ok
        rc, v = self.run_game(137, "70000", hang_ok=True, boot=HANG_AT_STOP, boot_at=71)
        self.assertEqual(rc, 4, v)
        # OOM-killed late in the grace: BAD whatever the time, the assert or the opt-in
        rc, v = self.run_game(137, "75020", oom="true", log=assert_line, hang_ok=True, boot=HANG_AT_STOP, boot_at=71)
        self.assertEqual(rc, 4, v)
        self.assertIn("BAD: the kernel OOM-killed a process in the container", v)
        rc, v = self.run_game(124, "60010", oom="true")
        self.assertEqual(rc, 4, v)
        # OOMKilled not readable (docker inspect failed or printed something else): BAD, even for a clean 124 or 0
        for oom in ("fail", "", "<no value>"):
            for code in (124, 0):
                rc, v = self.run_game(code, "60010", oom=oom)
                self.assertEqual(rc, 4, (oom, code, v))
                self.assertIn("BAD: the container's OOMKilled state is unknown", v)
        # no in-container time (the wrapper did not finish): a 137 is BAD
        rc, v = self.run_game(137, "none", log=assert_line, hang_ok=True)
        self.assertEqual(rc, 4, v)
        self.assertIn("after unknowns", v)


    def limits_run(self, limits: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "DOCKER_LIMITS": limits,
               "FAKE_RC": "0", "FAKE_MS": "1", "FAKE_OOM": "false", "FAKE_LOG": "", "FAKE_CALLS": str(self.tmp / "cl")}
        self.n += 1
        return subprocess.run(["bash", str(L2 / "run_game.sh"), "--title", "CUSA00000", "--game", str(self.tmp / "game"),
                               "--seconds", "1", "--out", str(self.tmp / f"lim{self.n}")],
                              env=env, capture_output=True, text=True, timeout=60)

    def test_limits_forms_and_ram_check(self) -> None:
        for ok in ("--cpus=1 --memory=2g --memory-swap=2g", "--cpus 1 --memory 2048m --memory-swap 2g",
                   "--memory-swap=3g --cpus=1 --memory 3G"):
            r = self.limits_run(ok)
            self.assertEqual(r.returncode, 0, (ok, r.stdout))
        for bad in ("--cpus=1 --memory-swap=2g", "--cpus=1 --memory= --memory-swap=2g", "--memory=2g --memory-swap=2g",
                    "--cpus=1 --memory=2g", "--cpus=1 --memory=2x --memory-swap=2g", "--cpus=1 --memory=g --memory-swap=2g",
                    "--cpus=1 --memory --memory-swap=2g"):
            r = self.limits_run(bad)
            self.assertEqual(r.returncode, 2, (bad, r.stdout))
        # the RAM check is on the container's --memory, not a fixed 4 GB
        r = self.limits_run("--cpus=1 --memory=1048576g --memory-swap=1048576g")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("RAM available (--memory=1048576g, at least 4 GB): stop", r.stdout)

    def test_stop_hang_needs_proof_of_life(self) -> None:
        # --stop-hang-ok accepts the 137 only when the plugin's boot-<TITLE>.txt shows frames up to the stop signal
        # (start + 60 s here); a deadlock earlier in the run that also ends in the kill after the grace is BAD.
        def hang(boot: str, boot_at: int) -> tuple[int, str]:
            return self.run_game(137, "75020", hang_ok=True, boot=boot, boot_at=boot_at)

        self.assertEqual(hang(HANG_AT_STOP, 71)[0], 0)
        self.assertEqual(hang(RECOVERED + HANG_AT_STOP, 71)[0], 0)      # a stall that recovered mid-run is fine
        rc, v = hang("", 0)                                              # no boot file at all
        self.assertEqual(rc, 4, v)
        self.assertIn("not a hang at the stop: no boot-CUSA00000.txt", v)
        rc, v = hang(DEADLOCK_20, 31)                                    # nothing written after the stall
        self.assertEqual(rc, 4, v)
        self.assertIn("boot-CUSA00000.txt was last written 29 s before the stop signal", v)
        rc, v = hang(DEADLOCK_20 + "   70.000 [t:9 f:1200] a later line of another thread\n", 71)
        self.assertEqual(rc, 4, v)
        self.assertIn("the frames stopped about 39 s before the stop signal", v)
        rc, v = hang("no stage line here\n", 71)
        self.assertEqual(rc, 4, v)
        self.assertIn("has no stage line", v)


# boot-<TITLE>.txt stage lines (seconds since the plugin start; the file's mtime is set in the fake docker run)
STALL = "{t:9.3f} [t:54 f:1200] STALL SNAPSHOT ({n}s no flip at flips=1200 vo=0): curBuf=2 where=game src=io\n"
HANG_AT_STOP = ("    5.000 [t:2 f:1] VideoOutSubmitFlip #1\n" + STALL.format(t=64.057, n=4) + STALL.format(t=70.061, n=10))
RECOVERED = STALL.format(t=24.0, n=4) + "   26.000 [t:54 f:900] stall over\n"
DEADLOCK_20 = "    5.000 [t:2 f:1] VideoOutSubmitFlip #1\n" + STALL.format(t=24.0, n=4) + STALL.format(t=30.0, n=10)


class Sources(unittest.TestCase):
    def test_run_game_wiring(self) -> None:
        self.assertNotIn("docker run --rm", RUN_GAME)
        self.assertIn("CNAME=vcfg-l2-$TITLE-$$", RUN_GAME)
        self.assertIn('docker run --init --name "$CNAME"', RUN_GAME)
        self.assertIn('remove_container() { docker rm -f "$CNAME"', RUN_GAME)
        self.assertIn("trap remove_container EXIT", RUN_GAME)
        self.assertIn("docker inspect -f '{{.State.OOMKilled}}' \"$CNAME\"", RUN_GAME)
        # the in-container run time is monotonic (/proc/uptime), not the wall clock
        self.assertNotIn("date +%s%N", RUN_GAME)
        self.assertEqual(RUN_GAME.count("< /proc/uptime"), 2)
        self.assertIn('elif [ "$STOP_HANG_OK" = 1 ] && [ "$RAN_MS" -ge $(((SECONDS_RUN + KILL_AFTER) * 1000)) ]', RUN_GAME)
        self.assertNotIn("RAN=$((SECONDS - T0))", RUN_GAME)


class RunJobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sys.path.insert(0, str(L2))
        try:
            import run_jobs  # pyright: ignore[reportMissingImports]
        finally:
            sys.path.remove(str(L2))
        cls.rj = run_jobs

    def test_limits(self) -> None:
        jl = self.rj.job_limits
        self.assertEqual(jl({}, None), ("--cpus=3 --memory=6g --memory-swap=6g", None))
        self.assertEqual(jl({"memory": "10g"}, ""), ("--cpus=3 --memory=10g --memory-swap=10g", None))
        lim, skip = jl({"memory": "10g"}, "--cpus=2 --memory=4g --memory-swap=4g")
        self.assertEqual(lim, "--cpus=2 --memory=4g --memory-swap=4g")
        self.assertIn("needs --memory=10g", skip)
        self.assertEqual(jl({"memory": "8g"}, "--cpus=4 --memory=10g --memory-swap=10g")[1], None)
        self.assertEqual(jl({"memory": "10240m"}, "--cpus=4 --memory=10g --memory-swap=10g")[1], None)
        # --memory X is read like --memory=X (as run_game.sh and run.sh take it); --memory-swap is not --memory
        self.assertEqual(jl({"memory": "8g"}, "--cpus 4 --memory 10g --memory-swap 10g")[1], None)
        self.assertIn("needs --memory=10g, DOCKER_LIMITS gives 4g", jl({"memory": "10g"}, "--cpus 2 --memory 4g")[1])
        lm = self.rj.limits_memory
        self.assertEqual([lm("--memory=6g"), lm("--cpus 1 --memory 6g"), lm("--memory-swap=6g"), lm("--memory")],
                         ["6g", "6g", None, None])
        for bad in ("--cpus=2 --memory-swap=4g", "--cpus=2 --memory"):
            with self.assertRaises(SystemExit):
                jl({}, bad)
        for bad in (10, "ten"):
            with self.assertRaises(SystemExit):
                jl({"memory": bad}, None)

    def test_stop_hang(self) -> None:
        self.assertEqual(self.rj.stop_hang_args({}), [])
        self.assertEqual(self.rj.stop_hang_args({"stop_hang_ok": True}), ["--stop-hang-ok"])
        with self.assertRaises(SystemExit):
            self.rj.stop_hang_args({"stop_hang_ok": "yes"})

    def test_jobs(self) -> None:
        jobs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (L2 / "jobs").glob("*.json")}
        hang = sorted(n for n, j in jobs.items() if j["l2"].get("stop_hang_ok"))
        self.assertEqual(hang, ["cusa03173-classic-base", "cusa03173-classic-flags", "cusa03173-classic-neo"])
        self.assertEqual(jobs["gnmdummy-vcfg-fg1"]["l2"]["memory"], "10g")
        self.assertEqual(jobs["sample-noprx"]["l2"]["memory"], "8g")
        # oom_adapt (default on) and oom_adapt_test: their boot lines in a classic boot log name no signal, so no job
        # needs a lookahead
        for n, j in jobs.items():
            crash = next(r["absent"] for r in j["assert"] if r["name"] == "no crash")
            self.assertNotIn("within 30 s", crash, n)
        main = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8", errors="replace")
        for marker in ('STAGE("oom_adapt: %s"', 'STAGE("oom_adapt_test: ON ('):
            on = main[main.index(marker):]
            self.assertNotRegex(on[:on.index(";")], "SIGSEGV|Segmentation fault")
        # debug_hooks.h logs "probe guard off: SIGSEGV handler replaced" without a crash; a real crash still matches
        src = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8", errors="replace")
        note = re.search(r'lg\("(probe guard off: SIGSEGV handler replaced[^"]*)\\n"', src)
        self.assertIsNotNone(note)
        note_line = note.group(1).replace("%p", "0x8000123")
        crash_line = "=== CRASH SIGSEGV (sig=11 code=1) at 12.345s | flips=3 ==="
        for n, j in jobs.items():
            crash = next(r["absent"] for r in j["assert"] if r["name"] == "no crash")
            self.assertIsNone(re.search(crash, note_line), n)
            self.assertIsNotNone(re.search(crash, crash_line), n)
            self.assertIsNotNone(re.search(crash, "Segmentation fault"), n)


if __name__ == "__main__":
    unittest.main()
