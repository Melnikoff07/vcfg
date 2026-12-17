#!/usr/bin/env python3
"""UPDFIX: the launcher's plugin self-update only moves forward, switches the three .prx as one set, rolls back
only to a verified backup, and offers (never forces) a rollback when a game did not start on the new set.

Host test (real update_client.c + Monocypher, local HTTP server, power cut at every file operation).
  python tools/tests/test_update_safety.py [--root TREE]
--root runs the same checks against another worktree (e.g. the base commit, where they are expected to fail).
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AP = argparse.ArgumentParser()
AP.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parents[2]))
ARGS = AP.parse_args()
ROOT = pathlib.Path(ARGS.root).resolve()
OUT = ROOT / "build" / "tests" / "update_safety_host"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])
sys.path.insert(0, str(ROOT / "tools" / "update"))
import keygen  # noqa: E402
import publish as pub  # noqa: E402
import record_build  # noqa: E402

FSELF = bytes.fromhex("4f153d1d00010112")
FILES = ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx")
B = 1795000000                     # launcher build (VCFG_BUILD_EPOCH) of the PKG on the test console
OK, NO_UPDATE, AVAILABLE, ROLLED_BACK = 0, 1, 2, 5
ERR_BAD_MANIFEST, ERR_FAULT_ABORT, ERR_BACKUP_BAD = -8, -14, -15

HAVE_HEALTH = "vcfg_update_health" in (ROOT / "launcher" / "src" / "update_client.h").read_text(encoding="utf-8")

C_WRAP = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "update_client.h"
#include "app.h"
#define X __declspec(dllexport)
typedef int (*FsFn)(const char *op, const char *a, const char *b);
static FsFn g_fs;
static int wrap_fs(void *ctx, const char *op, const char *a, const char *b)
{ (void)ctx; return g_fs ? g_fs(op, a ? a : "", b ? b : "") : 0; }
static VcfgUpdManifest g_m;
static VcfgUpdateOps mk_ops(FsFn fs)
{ VcfgUpdateOps o; memset(&o, 0, sizeof(o)); g_fs = fs; o.on_fs_op = fs ? wrap_fs : NULL; o.http_timeout_override_ms = 3000; return o; }
X int t_app_version_size(void) { return (int)sizeof(((App *)0)->version); }
X int t_check(const char *dir, const char *pkgv, int port, uint64_t build, const uint8_t *pk0, const uint8_t *pk1,
              char *ver, size_t cap)
{
    VcfgUpdateEnv e = { dir, "127.0.0.1", port, "/vcfg/beta", build, pkgv, pk0, pk1 };
    VcfgUpdateOps o = mk_ops(NULL);
    int slot = -1;
    memset(&g_m, 0, sizeof(g_m));
    int rc = vcfg_update_check_remote(&e, &o, 0, &g_m, &slot);
    snprintf(ver, cap, "%s", g_m.version);
    return rc;
}
X int t_apply(const char *dir, const char *pkgv, int port, uint64_t build, FsFn fs)
{
    VcfgUpdateEnv e = { dir, "127.0.0.1", port, "/vcfg/beta", build, pkgv, NULL, NULL };
    VcfgUpdateOps o = mk_ops(fs);
    return vcfg_update_apply(&e, &o, &g_m);
}
X int t_recover(const char *dir, const char *pkgv, uint64_t build, FsFn fs)
{
    VcfgUpdateEnv e = { dir, NULL, 80, "/vcfg/beta", build, pkgv, NULL, NULL };
    VcfgUpdateOps o = mk_ops(fs);
    char msg[128];
    return vcfg_update_recover(&e, &o, msg, sizeof(msg));
}
X int t_rollback(const char *dir, const char *pkgv, uint64_t build, FsFn fs)
{
    VcfgUpdateEnv e = { dir, NULL, 80, "/vcfg/beta", build, pkgv, NULL, NULL };
    VcfgUpdateOps o = mk_ops(fs);
    char v[32];
    return vcfg_update_rollback(&e, &o, v, sizeof(v));
}
X int t_info(const char *dir, const char *pkgv, uint64_t build, char *inst, char *prev, int *can_rb, int *is_upd)
{
    VcfgUpdateEnv e = { dir, NULL, 80, "/vcfg/beta", build, pkgv, NULL, NULL };
    VcfgUpdInfo i;
    int ok = vcfg_update_get_info(&e, &i);
    snprintf(inst, 32, "%s", i.installed_ver);
    snprintf(prev, 32, "%s", i.prev_ver);
    *can_rb = i.can_rollback; *is_upd = i.is_updated;
    return ok;
}
X int t_reinstall(const char *dir, uint64_t build)
{
    VcfgUpdateEnv e = { dir, NULL, 80, "/vcfg/beta", build, "pkg", NULL, NULL };
    return vcfg_update_on_pkg_reinstall(&e, NULL);
}
#ifdef HAVE_HEALTH
X int t_health(const char *log_dir, const char *ver, const char *ids, int *out5, char *first)
{
    const char *t[16]; char buf[16][16]; int n = 0;
    for (const char *p = ids; *p && n < 16; ) {
        size_t k = 0; while (p[k] && p[k] != ',' && k < 15) { buf[n][k] = p[k]; k++; }
        buf[n][k] = 0; t[n] = buf[n]; n++; p += k; if (*p == ',') p++;
    }
    VcfgUpdHealth h;
    int r = vcfg_update_health(log_dir, ver, t, n, &h);
    out5[0] = h.started; out5[1] = h.no_frame; out5[2] = h.fg_short; out5[3] = h.bad; out5[4] = r;
    snprintf(first, 16, "%s", h.first_bad);
    return r;
}
#endif
'''

FS_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p)


def build_lib() -> ctypes.CDLL:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "wrap.c").write_text(C_WRAP, encoding="utf-8")
    dll = OUT / "update_safety.dll"
    src = ROOT / "launcher" / "src"
    cmd = [str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-shared", "-O1", "-Wall", "-Wextra",
           "-Wno-deprecated-declarations", "-Wno-unused-function", f"-I{src}",
           *(["-DHAVE_HEALTH=1"] if HAVE_HEALTH else []),
           str(OUT / "wrap.c"), str(src / "update_client.c"), str(src / "update_crypto.c"),
           str(ROOT / "launcher" / "third_party" / "monocypher.c"),
           str(ROOT / "launcher" / "third_party" / "monocypher-ed25519.c"), "-lws2_32", "-o", str(dll)]
    subprocess.run(cmd, check=True)
    lib = ctypes.CDLL(str(dll))
    s, i, u, p, v = ctypes.c_char_p, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t
    lib.t_check.argtypes = [s, s, i, u, s, s, s, v]
    lib.t_apply.argtypes = [s, s, i, u, p]
    lib.t_recover.argtypes = [s, s, u, p]
    lib.t_rollback.argtypes = [s, s, u, p]
    lib.t_info.argtypes = [s, s, u, s, s, ctypes.POINTER(i), ctypes.POINTER(i)]
    lib.t_reinstall.argtypes = [s, u]
    if HAVE_HEALTH:
        lib.t_health.argtypes = [s, s, s, ctypes.POINTER(i), s]
    return lib


class Server:
    def __init__(self, root: pathlib.Path):
        self.override: dict[str, bytes] = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                data = outer.override.get(self.path)
                if data is None:
                    fp = root / self.path.lstrip("/")
                    data = fp.read_bytes() if fp.is_file() else None
                self.send_response(200 if data is not None else 404)
                self.send_header("Content-Length", str(len(data or b"")))
                self.send_header("Connection", "close")
                self.end_headers()
                if data:
                    self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


FAILS: list[str] = []
PASSES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASSES if cond else FAILS).append(name + (f" ({detail})" if detail and not cond else ""))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{'' if cond else ': ' + detail}")


def mkset(tag: str, n: int) -> dict[str, bytes]:
    a = FSELF + (tag + "_NEW_").encode() * n
    c = FSELF + (tag + "_CLS_").encode() * (n + 7)
    return {"vcfg16.prx": a, "vcfg_classic51.prx": c, "vcfg_alt_16.prx": c}


def live(d: pathlib.Path, suffix: str = "") -> dict:
    return {f: (d / (f + suffix)).read_bytes() if (d / (f + suffix)).is_file() else None for f in FILES}


def which(d: pathlib.Path, sets: dict, suffix: str = "") -> str | None:
    cur = live(d, suffix)
    if all(v is None for v in cur.values()):
        return "none"
    for k, s in sets.items():
        if cur == s:
            return k
    return None


def sandbox(base: pathlib.Path, name: str, files: dict[str, bytes]) -> pathlib.Path:
    d = base / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for k, v in files.items():
        (d / k).write_bytes(v)
    return d


def clone(src: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def counting_cb(store: list):
    return FS_CB(lambda op, a, b: (store.append(op.decode()), 0)[1])


def cut_cb(at: int):
    st = [0]

    def f(op, a, b):
        st[0] += 1
        return 1 if st[0] == at else 0
    return FS_CB(f)


def main() -> int:
    lib = build_lib()
    print(f"[INFO] root={ROOT} health_api={HAVE_HEALTH}")
    td = pathlib.Path(tempfile.mkdtemp(prefix="updsafety_"))
    try:
        keys = td / "keys"
        assert keygen.main(["--out-dir", str(keys)]) == 0
        pk0 = bytes.fromhex((keys / "vcfg_update_primary_pub.hex").read_text().strip())
        pk1 = bytes.fromhex((keys / "vcfg_update_next_pub.hex").read_text().strip())
        priv = keys / "vcfg_update_primary_priv.pem"
        repo = td / "repo"
        repo.mkdir()
        for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "T"]):
            subprocess.run(["git", "-C", str(repo), *a], check=True)
        (repo / ".gitignore").write_bytes(b"build/\n")
        (repo / "VERSION").write_bytes(b"2.37-beta15\n")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
        www = td / "www"
        chan = www / "vcfg" / "beta"

        def publish(version: str, s: dict, seq: int | None):
            (repo / "VERSION").write_bytes((version + "\n").encode())
            subprocess.run(["git", "-C", str(repo), "commit", "-qam", version], check=True)
            (repo / "build" / "vcfg").mkdir(parents=True, exist_ok=True)
            (repo / "build" / "classic").mkdir(parents=True, exist_ok=True)
            (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(s["vcfg16.prx"])
            (repo / "build" / "classic" / "vcfg_classic.prx").write_bytes(s["vcfg_classic51.prx"])
            record_build.record_artifact(repo, "build/vcfg/vcfg.prx")
            record_build.record_artifact(repo, "build/classic/vcfg_classic.prx")
            pub.publish(repo, priv, min_launcher_build=B, changelog_en=f"Release {version}", changelog_ru=None,
                        out_dir=www, seq=seq)
            return (chan / "manifest.json").read_bytes(), (chan / "manifest.sig").read_bytes()

        v0, v1, v2, v3 = mkset("V0", 60), mkset("V1", 61), mkset("V2", 62), mkset("V3", 63)
        SETS = {"v0": v0, "v1": v1, "v2": v2, "v3": v3}
        ver = ctypes.create_string_buffer(32)
        srv = Server(www)
        P = b"2.37-beta15"

        def chk(d, build=B):
            return lib.t_check(str(d).encode(), P, srv.port, build, pk0, pk1, ver, 32)

        def apply(d, fs=None, build=B):
            return lib.t_apply(str(d).encode(), P, srv.port, build, ctypes.cast(fs, ctypes.c_void_p).value if fs else None)

        def recover(d, fs=None):
            return lib.t_recover(str(d).encode(), P, B, ctypes.cast(fs, ctypes.c_void_p).value if fs else None)

        def rollback(d, fs=None):
            return lib.t_rollback(str(d).encode(), P, B, ctypes.cast(fs, ctypes.c_void_p).value if fs else None)

        def info(d, build=B):
            inst, prev = ctypes.create_string_buffer(32), ctypes.create_string_buffer(32)
            cr, iu = ctypes.c_int(), ctypes.c_int()
            lib.t_info(str(d).encode(), P, build, inst, prev, ctypes.byref(cr), ctypes.byref(iu))
            return inst.value.decode(), prev.value.decode(), cr.value, iu.value

        try:
            # ---------- H1: only forward ----------
            m16, s16 = publish("2.37-beta16", v1, B + 100)
            m17, s17 = publish("2.37-beta17", v2, B + 200)
            d = sandbox(td, "h1", v0)
            assert chk(d) == AVAILABLE and apply(d) == OK and info(d)[0] == "2.37-beta17"
            srv.override = {"/vcfg/beta/manifest.json": m16, "/vcfg/beta/manifest.sig": s16}
            rc = chk(d)
            rca = apply(d)
            check("H1 replayed older signed manifest is not offered", rc == NO_UPDATE, f"check rc={rc}")
            check("H1 apply refuses the older manifest", rca == NO_UPDATE and live(d) == v2, f"apply rc={rca}")
            d_pkg = sandbox(td, "h1_pkg", v3)
            rc = chk(d_pkg, build=B + 150)   # a PKG built after beta16 was published, server still on beta16
            check("H1 newer hand-installed PKG is not offered the older server build", rc == NO_UPDATE, f"rc={rc}")
            srv.override = {}
            raw = json.loads(m17)
            raw.pop("seq", None)
            raw["version"] = "2.37-beta99"
            body = (json.dumps(raw, indent=2) + "\n").encode()
            sig, _ = pub.sign_and_verify_ed25519(priv, body)
            srv.override = {"/vcfg/beta/manifest.json": body, "/vcfg/beta/manifest.sig": sig}
            rc = chk(sandbox(td, "h1_noseq", v0))
            check("H1 signed manifest without seq is refused", rc == ERR_BAD_MANIFEST, f"rc={rc}")
            srv.override = {}

            # rollback: the build left behind is offered (06 BETA), not pushed; a newer seq is pushed again
            d = sandbox(td, "h1_rb", v0)
            srv.override = {"/vcfg/beta/manifest.json": m16, "/vcfg/beta/manifest.sig": s16}
            assert chk(d) == AVAILABLE and apply(d) == OK
            srv.override = {}
            assert chk(d) == AVAILABLE and apply(d) == OK and live(d) == v2
            rrb = rollback(d)
            assert rrb == OK and live(d) == v1, rrb
            rc = chk(d)
            check("H1 after a manual rollback the left build is offered, not pushed", rc == ROLLED_BACK, f"rc={rc}")
            rca = apply(d)
            check("H1 ... and the user can still install it", rca == OK and live(d) == v2, f"rc={rca}")

            # withdraw: beta18 is bad -> re-sign beta17's files under a newer seq
            good = td / "good_manifest_17.json"
            good.write_bytes(m17)
            publish("2.37-beta18", v3, B + 300)
            on18 = sandbox(td, "w18", v0)
            assert chk(on18) == AVAILABLE and apply(on18) == OK and live(on18) == v3
            on17 = sandbox(td, "w17", v0)
            srv.override = {"/vcfg/beta/manifest.json": m17, "/vcfg/beta/manifest.sig": s17}
            assert chk(on17) == AVAILABLE and apply(on17) == OK and live(on17) == v2
            srv.override = {}
            try:
                res = pub.withdraw(good, priv, min_launcher_build=B, changelog_en="Back to beta17: beta18 withdrawn",
                                   changelog_ru=None, out_dir=www)
                wseq = res["seq"]
                rc18 = chk(on18)
                ra18 = apply(on18) if rc18 == AVAILABLE else rc18
                rc17 = chk(on17)
                check("WITHDRAW console on the bad build gets the good one back",
                      rc18 == AVAILABLE and ver.value == b"2.37-beta17" and ra18 == OK and live(on18) == v2,
                      f"rc={rc18} ver={ver.value} apply={ra18}")
                check("WITHDRAW console on the good build is not bothered", rc17 == NO_UPDATE, f"rc={rc17}")
                check("WITHDRAW seq is above the bad build's", wseq > B + 300, f"seq={wseq}")
            except Exception as exc:
                check("WITHDRAW publish.py --withdraw-to", False, repr(exc))
            # publish refuses seq going backwards or below the PKG floor
            for n, (label, seq) in enumerate((("not above the last seq", B + 250), ("not above min_launcher_build", B))):
                try:
                    publish(f"2.37-beta{19 + n}", mkset("V9", 64 + n), seq)
                    check(f"H1 publish refuses seq {label}", False, "published")
                except Exception as exc:
                    check(f"H1 publish refuses seq {label}", "seq" in str(exc), repr(exc))
            try:
                publish("2.37-dev1", mkset("V8", 64), None)
                check("M1 publish refuses VERSION 2.37-dev1", False, "published")
            except Exception as exc:
                check("M1 publish refuses VERSION 2.37-dev1", "dev" in str(exc).lower(), repr(exc))

            # M1b: built from uncommitted sources, then the sources reverted -> the record says dirty, publish refuses
            (repo / "VERSION").write_bytes(b"2.37-beta21\n")
            (repo / "src.c").write_bytes(b"int a;\n")
            subprocess.run(["git", "-C", str(repo), "add", "src.c"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qam", "beta21"], check=True)
            (repo / "src.c").write_bytes(b"int a = 1; /* uncommitted */\n")
            s21 = mkset("V7", 65)
            (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(s21["vcfg16.prx"])
            (repo / "build" / "classic" / "vcfg_classic.prx").write_bytes(s21["vcfg_classic51.prx"])
            record_build.record_artifact(repo, "build/vcfg/vcfg.prx")
            record_build.record_artifact(repo, "build/classic/vcfg_classic.prx")
            subprocess.run(["git", "-C", str(repo), "checkout", "--", "src.c"], check=True)
            try:
                pub.publish(repo, priv, min_launcher_build=B, changelog_en="dirty", changelog_ru=None,
                            out_dir=td / "www_dirty")
                check("M1 publish refuses a PRX built from uncommitted sources", False, "published")
            except Exception as exc:
                check("M1 publish refuses a PRX built from uncommitted sources", "uncommitted" in str(exc), repr(exc))

            # ---------- H2: v0 -> v1 -> v2, power cut at every step (and inside the recovery) ----------
            srv.override = {"/vcfg/beta/manifest.json": m16, "/vcfg/beta/manifest.sig": s16}
            after_v1 = sandbox(td, "h2_after_v1", v0)
            assert chk(after_v1) == AVAILABLE and apply(after_v1) == OK and live(after_v1) == v1
            srv.override = {"/vcfg/beta/manifest.json": m17, "/vcfg/beta/manifest.sig": s17}
            ops: list = []
            probe = clone(after_v1, td / "h2_probe")
            assert chk(probe) == AVAILABLE and apply(probe, counting_cb(ops)) == OK and live(probe) == v2
            n_apply = len(ops)
            combos = mixed = 0
            bad = []
            for k in range(1, n_apply + 1):
                for lost_new in (False, True):
                    st = clone(after_v1, td / "h2_cut")
                    rc = apply(st, cut_cb(k))
                    if rc != ERR_FAULT_ABORT:
                        continue
                    if lost_new and (st / "vcfg_alt_16.prx.new").is_file():
                        (st / "vcfg_alt_16.prx.new").unlink()     # audit 2A: a .new lost as well
                    elif lost_new:
                        continue
                    rops: list = []
                    recover(clone(st, td / "h2_rprobe"), counting_cb(rops))
                    for j in range(0, len(rops) + 1):
                        s2 = clone(st, td / "h2_rcut")
                        if j:
                            recover(s2, cut_cb(j))
                        recover(s2)
                        combos += 1
                        w = which(s2, SETS)
                        wo = which(s2, SETS, ".old")
                        inst, prev, can_rb, _ = info(s2)
                        okset = w in ("v1", "v2")
                        okold = wo == "none" or (wo is not None and wo != w)
                        okinfo = (w == "v2" and inst == "2.37-beta17") or (w == "v1" and inst == "2.37-beta16")
                        okrb = (not can_rb) or (wo is not None and wo != "none")
                        if not (okset and okold and okinfo and okrb):
                            mixed += 1
                            if len(bad) < 3:
                                bad.append(f"cut={k} lost_new={lost_new} rcut={j} live={w} old={wo} info={inst}/{prev}/{can_rb}")
            check(f"H2 second update: every power cut ({n_apply} apply steps x recovery cuts, {combos} runs) ends "
                  "with one whole set live, a whole or no backup, records that match", mixed == 0,
                  f"{mixed} bad, e.g. {bad}")

            # rollback v2 -> v1 cut at every step (and inside the recovery)
            after_v2 = clone(probe, td / "h2_after_v2")
            rbops: list = []
            assert rollback(clone(after_v2, td / "rb_probe"), counting_cb(rbops)) == OK
            rb_bad = []
            rb_runs = 0
            for k in range(1, len(rbops) + 1):
                st = clone(after_v2, td / "rb_cut")
                if rollback(st, cut_cb(k)) != ERR_FAULT_ABORT:
                    continue
                rops = []
                recover(clone(st, td / "rb_rprobe"), counting_cb(rops))
                for j in range(0, len(rops) + 1):
                    s2 = clone(st, td / "rb_rcut")
                    if j:
                        recover(s2, cut_cb(j))
                    recover(s2)
                    rb_runs += 1
                    w = which(s2, SETS)
                    if w not in ("v1", "v2") or info(s2)[0] != {"v1": "2.37-beta16", "v2": "2.37-beta17"}.get(w):
                        rb_bad.append(f"cut={k} rcut={j} live={w} info={info(s2)}")
            check(f"H2 rollback: every power cut ({len(rbops)} steps, {rb_runs} runs) ends with one whole set",
                  not rb_bad, f"{len(rb_bad)} bad, e.g. {rb_bad[:3]}")

            # ---------- H3: a damaged .old is not restored ----------
            d = clone(after_v2, td / "h3")
            cor = bytearray((d / "vcfg_classic51.prx.old").read_bytes())
            cor[-1] ^= 0xFF
            (d / "vcfg_classic51.prx.old").write_bytes(bytes(cor))
            rc = rollback(d)
            check("H3 rollback refuses a .old that does not match its recorded hash",
                  rc != OK and live(d) == v2 and (d / "vcfg_classic51.prx.old").read_bytes() == bytes(cor),
                  f"rc={rc} live={which(d, SETS)}")
            check("H3 the refusal is BACKUP_BAD", rc == ERR_BACKUP_BAD, f"rc={rc}")

            # ---------- M2 / M3 / M4 ----------
            main_c = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
            i0 = main_c.index("static void do_clean(App *a)")
            dc = main_c[i0:main_c.index("static uint64_t exp_sig(", i0)]
            rb_fn = main_c[main_c.index("static void do_update_rollback(App *a)"):]
            rb_fn = rb_fn[:rb_fn.index("\n}\n")]
            check("M2 TURN OFF / WIPE ALL also removes the update backup and records",
                  "vcfg_update_on_pkg_reinstall" in dc)
            check("M2 no rollback while VCFG is turned off", "is_off()" in rb_fn)
            env_fn = main_c[main_c.index("static VcfgUpdateEnv upd_make_env("):]
            env_fn = env_fn[:env_fn.index("\n}\n")]
            check("M3 the updater compares the full PKG version (not the 16-byte App.version copy)",
                  lib.t_app_version_size() >= 32 or "e.pkg_version    = VCFG_VERSION;" in env_fn,
                  f"sizeof(App.version)={lib.t_app_version_size()}")
            d = clone(after_v2, td / "m4")
            inst, prev, can_rb, is_upd = info(d, build=B + 5000)
            check("M4 a backup made under an older launcher build is not offered", can_rb == 0,
                  f"info={inst}/{prev}/{can_rb}/{is_upd}")

            # ---------- safety net ----------
            if HAVE_HEALTH:
                logd = td / "bb_probe"
                logd.mkdir()
                head = "    0.001 [t:1 f:0] plugin_load enter: title={t} (family={t}) version={v} engine=classic neo=0\n"
                (logd / "boot-CUSA00001.txt").write_text(head.format(t="CUSA00001", v="2.37-beta17") +
                                                         "    0.500 [t:1 f:0] gpu init\n", encoding="utf-8")
                (logd / "boot-CUSA00002.txt").write_text(head.format(t="CUSA00002", v="2.37-beta17") +
                                                         "    9.000 [t:3 f:500] late60 ok\n", encoding="utf-8")
                (logd / "boot-CUSA00003.txt").write_text(head.format(t="CUSA00003", v="2.37-beta16") +
                                                         "    0.500 [t:1 f:0] gpu init\n", encoding="utf-8")
                (logd / "boot-CUSA00004.txt").write_text(head.format(t="CUSA00004", v="2.37-beta17") +
                                                         "    5.000 [t:3 f:300] late60 armed\n", encoding="utf-8")
                (logd / "late60-CUSA00004.strike").write_text("armed\n")
                (logd / "vcfg_ver_CUSA00004").write_text("2.37-beta17\n")
                (logd / "late60-CUSA00002.strike").write_text("armed\n")
                (logd / "vcfg_ver_CUSA00002").write_text("2.37-beta16\n")   # an older version's strike: not ours
                out5 = (ctypes.c_int * 5)()
                first = ctypes.create_string_buffer(16)
                lib.t_health(str(logd).encode(), b"2.37-beta17", b"CUSA00001,CUSA00002,CUSA00003,CUSA00004,CUSA00005",
                             out5, first)
                got = list(out5)
                check("NET health scan: started 3, no first frame 1, FG short 1, bad 2, first bad CUSA00001",
                      got == [3, 1, 1, 2, 1] and first.value == b"CUSA00001", f"got={got} first={first.value}")
                (logd / "boot-CUSA00001.txt").unlink()
                (logd / "late60-CUSA00004.strike").unlink()
                lib.t_health(str(logd).encode(), b"2.37-beta17", b"CUSA00002,CUSA00004", out5, first)
                check("NET healthy games -> no offer", list(out5) == [2, 0, 0, 0, 0], f"got={list(out5)}")
            else:
                check("NET vcfg_update_health exists", False, "no safety-net API in this tree")
            app_c = (ROOT / "launcher" / "src" / "app.c").read_text(encoding="utf-8")
            check("NET the launcher offers the rollback in a modal (CROSS restores, CIRCLE keeps), never silently",
                  "upd_health_check(a)" in main_c and "ACT_UPDATE_HEALTH_KEEP" in app_c and
                  "a->upd_prompt = 0; return ACT_UPDATE_ROLLBACK;" in app_c)
        finally:
            srv.close()
    finally:
        shutil.rmtree(td, ignore_errors=True)

    print(f"test_update_safety: {len(PASSES)} passed, {len(FAILS)} failed")
    for f in FAILS:
        print("  FAIL:", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
