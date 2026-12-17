#!/usr/bin/env python3
"""Rehearse the whole plugin update pipeline on the PC: no console, no real server, loopback only.

  python tools/update/rehearse.py [--work DIR]

A THROWAWAY key pair (keygen.py into --work) signs; publish.py (the CLI) stages a tree shaped like
the server's /vcfg/beta; `python -m http.server --bind 127.0.0.1` serves it; verify_server.py checks it; the
launcher's real update client (launcher/src/update_client.c + Monocypher, built for the host like the host tests)
plays a console: fresh PKG set -> N, N -> N+1, replay of N, truncated blob, one wrong hash, a power cut between file 2
and 3 + recovery, rollback, --withdraw-to. Prints a PASS/FAIL table; exit 0 = all PASS. launcher/src/update_keys.h is
not touched (the throwaway public keys go to the client as arguments).
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import pathlib
import os
import shutil
import socket
import stat
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
UPD = ROOT / "tools" / "update"
PY = sys.executable
FSELF = bytes.fromhex("4f153d1d00010112")
FILES = ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx")
B = 1795000000            # the test console's PKG build epoch (VCFG_BUILD_EPOCH)
OK, NO_UPDATE, AVAILABLE = 0, 1, 2
RC = {0: "OK", 1: "NO_UPDATE", 2: "AVAILABLE", 3: "NEEDS_NEW_PKG", 5: "AVAILABLE_ROLLED_BACK", -3: "ERR_TRUNCATED",
      -9: "ERR_HASH_MISMATCH", -14: "FAULT_ABORT(power cut)", 1001: "REC_COMPLETED_NEW", 1002: "REC_RESTORED_OLD"}

WRAP = r'''
#include <stdio.h>
#include <string.h>
#include "update_client.h"
#define X __declspec(dllexport)
typedef int (*FsFn)(const char *op, const char *a, const char *b);
static FsFn g_fs;
static int wrap_fs(void *c, const char *op, const char *a, const char *b) { (void)c; return g_fs ? g_fs(op, a, b ? b : "") : 0; }
static VcfgUpdManifest g_m;
static VcfgUpdateOps ops(FsFn fs) { VcfgUpdateOps o; memset(&o, 0, sizeof(o)); g_fs = fs; o.on_fs_op = fs ? wrap_fs : NULL;
    o.http_timeout_override_ms = 4000; return o; }
X int r_check(const char *d, int port, const uint8_t *pk0, const uint8_t *pk1, char *ver)
{ VcfgUpdateEnv e = { d, "127.0.0.1", port, "/vcfg/beta", 1795000000ull, "2.37-beta20", pk0, pk1 };
  VcfgUpdateOps o = ops(NULL); int slot; memset(&g_m, 0, sizeof(g_m));
  int rc = vcfg_update_check_remote(&e, &o, 0, &g_m, &slot); snprintf(ver, 32, "%s", g_m.version); return rc; }
X int r_apply(const char *d, int port, FsFn fs)
{ VcfgUpdateEnv e = { d, "127.0.0.1", port, "/vcfg/beta", 1795000000ull, "2.37-beta20", NULL, NULL };
  VcfgUpdateOps o = ops(fs); return vcfg_update_apply(&e, &o, &g_m); }
X int r_recover(const char *d)
{ VcfgUpdateEnv e = { d, NULL, 80, "/vcfg/beta", 1795000000ull, "2.37-beta20", NULL, NULL }; char m[128];
  return vcfg_update_recover(&e, NULL, m, sizeof(m)); }
X int r_rollback(const char *d, char *ver)
{ VcfgUpdateEnv e = { d, NULL, 80, "/vcfg/beta", 1795000000ull, "2.37-beta20", NULL, NULL };
  return vcfg_update_rollback(&e, NULL, ver, 32); }
X int r_info(const char *d, char *inst, char *prev, unsigned long long *seq)
{ VcfgUpdateEnv e = { d, NULL, 80, "/vcfg/beta", 1795000000ull, "2.37-beta20", NULL, NULL }; VcfgUpdInfo i;
  vcfg_update_get_info(&e, &i); snprintf(inst, 32, "%s", i.installed_ver); snprintf(prev, 32, "%s", i.prev_ver);
  *seq = i.installed_seq; return i.can_rollback; }
'''
FS_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p)
ROWS: list[tuple[str, bool, str]] = []


def row(step: str, ok: bool, detail: str) -> None:
    ROWS.append((step, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {step:58s} {detail}", flush=True)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def main() -> int:
    ap = argparse.ArgumentParser()
    # outside any git repository: keygen.py refuses to write private keys (even throwaway ones) inside one
    ap.add_argument("--work", default=str(pathlib.Path(__import__("tempfile").gettempdir()) / "vcfg-rehearse"))
    work = pathlib.Path(ap.parse_args().work).resolve()
    if work.exists():   # git objects are read-only on Windows
        shutil.rmtree(work, onerror=lambda fn, path, exc: (os.chmod(path, stat.S_IWRITE), fn(path)))
    work.mkdir(parents=True)
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])

    # client for the host (same sources as tools/tests/test_update_*.py)
    (work / "wrap.c").write_text(WRAP, encoding="utf-8")
    src = ROOT / "launcher" / "src"
    dll = work / "client.dll"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-shared", "-O1", f"-I{src}",
                    "-Wno-deprecated-declarations", str(work / "wrap.c"), str(src / "update_client.c"),
                    str(src / "update_crypto.c"), str(ROOT / "launcher" / "third_party" / "monocypher.c"),
                    str(ROOT / "launcher" / "third_party" / "monocypher-ed25519.c"), "-lws2_32", "-o", str(dll)], check=True)
    L = ctypes.CDLL(str(dll))
    L.r_check.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    L.r_apply.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
    L.r_recover.argtypes = [ctypes.c_char_p]
    L.r_rollback.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    L.r_info.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_ulonglong)]

    # 1. throwaway keys (scratch only)
    keys = work / "throwaway_keys"
    r = run([PY, str(UPD / "keygen.py"), "--out-dir", str(keys)])
    if not (keys / "vcfg_update_primary_pub.hex").exists():
        print("FAIL  keygen.py throwaway pair: no key written (is --work inside a git repository?)"); return 1
    pk0 = (keys / "vcfg_update_primary_pub.hex").read_text().strip()
    pk1 = (keys / "vcfg_update_next_pub.hex").read_text().strip()
    priv = keys / "vcfg_update_primary_priv.pem"
    row("keygen.py throwaway pair", r.returncode == 0 and priv.is_file(), f"primary pub {pk0[:16]}...")

    # a release tree: clean git, VERSION, two built PRX recorded by record_build.py (as build.ps1 does)
    tree = work / "tree"
    tree.mkdir()
    for a in (["init", "-q"], ["config", "user.email", "r@r"], ["config", "user.name", "R"]):
        run(["git", "-C", str(tree), *a])
    (tree / ".gitignore").write_text("build/\n")
    (tree / "VERSION").write_text("2.37-beta20\n")
    run(["git", "-C", str(tree), "add", "."])
    run(["git", "-C", str(tree), "commit", "-qm", "init"])
    stage = work / "stage"
    state = stage / "publish_state.json"
    hist = stage / "history"

    def sets(tag: str) -> dict[str, bytes]:
        a = FSELF + tag.encode() * 4000
        c = FSELF + (tag + "C").encode() * 5000
        return {"vcfg16.prx": a, "vcfg_classic51.prx": c, "vcfg_alt_16.prx": c}

    def build_and_publish(version: str, s: dict[str, bytes]) -> tuple[int, str]:
        (tree / "VERSION").write_text(version + "\n")
        run(["git", "-C", str(tree), "commit", "-qam", version])
        for rel, key in (("build/vcfg/vcfg.prx", "vcfg16.prx"), ("build/classic/vcfg_classic.prx", "vcfg_classic51.prx")):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_bytes(s[key])
            run([PY, str(UPD / "record_build.py"), "--tree", str(tree), rel])
        r = run([PY, str(UPD / "publish.py"), "--tree", str(tree), "--key", str(priv), "--min-launcher-build", str(B),
                 "--changelog", f"Release {version}", "--out", str(stage), "--state-file", str(state)])
        m = json.loads((stage / "vcfg" / "beta" / "manifest.json").read_text(encoding="utf-8"))
        hist.mkdir(parents=True, exist_ok=True)
        shutil.copy(stage / "vcfg" / "beta" / "manifest.json", hist / f"manifest-{version}-{m['seq']}.json")
        shutil.copy(stage / "vcfg" / "beta" / "manifest.sig", hist / f"manifest-{version}-{m['seq']}.sig")
        return (m["seq"] if r.returncode == 0 else -1), r.stdout + r.stderr

    v0, v1, v2, v3, v4 = (sets(t) for t in ("PKG0", "REL1", "REL2", "REL3", "BAD4"))
    seq_n, out = build_and_publish("2.37-beta21", v1)
    row("publish.py --tree (seq N)", seq_n > B, f"seq N={seq_n}")

    # serve the stage like the server: python -m http.server on 127.0.0.1
    sk = socket.socket()
    sk.bind(("127.0.0.1", 0))
    port = sk.getsockname()[1]
    sk.close()
    srv = subprocess.Popen([PY, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(stage)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"[INFO] http.server pid {srv.pid} on 127.0.0.1:{port}", flush=True)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        url = f"http://127.0.0.1:{port}/vcfg/beta"
        r = run([PY, str(UPD / "verify_server.py"), "--url", url, "--pubkey-hex", pk0, "--pubkey-hex", pk1,
                 "--expect-version", "2.37-beta21"])
        row("verify_server.py against the served stage", r.returncode == 0, (r.stdout + r.stderr).strip()[:90])

        ver = ctypes.create_string_buffer(32)
        P0, P1 = pk0.encode() and bytes.fromhex(pk0), bytes.fromhex(pk1)

        def console(name: str, s: dict[str, bytes]) -> pathlib.Path:
            d = work / "consoles" / name / "plugins"
            d.mkdir(parents=True)
            for k, v in s.items():
                (d / k).write_bytes(v)
            return d

        def live(d):
            return {k: (d / k).read_bytes() if (d / k).is_file() else None for k in FILES}

        def info(d):
            i, p, q = ctypes.create_string_buffer(32), ctypes.create_string_buffer(32), ctypes.c_ulonglong()
            rb = L.r_info(str(d).encode(), i, p, ctypes.byref(q))
            return i.value.decode(), p.value.decode(), q.value, rb

        def chk(d):
            return L.r_check(str(d).encode(), port, P0, P1, ver)

        # fresh PKG install (no recorded seq) -> N
        c = console("A", v0)
        rc = chk(c)
        ra = L.r_apply(str(c).encode(), port, None)
        row("fresh PKG set (no recorded seq) -> update to N", rc == AVAILABLE and ra == OK and live(c) == v1,
            f"check={RC.get(rc, rc)} apply={RC.get(ra, ra)} info={info(c)}")
        # N -> N+1
        seq_n1, _ = build_and_publish("2.37-beta22", v2)
        rc = chk(c)
        ra = L.r_apply(str(c).encode(), port, None)
        row("N -> N+1", seq_n1 > seq_n and rc == AVAILABLE and ra == OK and live(c) == v2,
            f"seq={seq_n1} check={RC.get(rc, rc)} apply={RC.get(ra, ra)} info={info(c)}")
        # replay of N (old manifest + sig served again)
        cur_m = (stage / "vcfg" / "beta" / "manifest.json").read_bytes()
        cur_s = (stage / "vcfg" / "beta" / "manifest.sig").read_bytes()
        shutil.copy(hist / f"manifest-2.37-beta21-{seq_n}.json", stage / "vcfg" / "beta" / "manifest.json")
        shutil.copy(hist / f"manifest-2.37-beta21-{seq_n}.sig", stage / "vcfg" / "beta" / "manifest.sig")
        rc = chk(c)
        ra = L.r_apply(str(c).encode(), port, None)
        row("replay of N while N+1 installed is refused", rc == NO_UPDATE and ra == NO_UPDATE and live(c) == v2,
            f"check={RC.get(rc, rc)} apply={RC.get(ra, ra)}")
        (stage / "vcfg" / "beta" / "manifest.json").write_bytes(cur_m)
        (stage / "vcfg" / "beta" / "manifest.sig").write_bytes(cur_s)

        # N+2 published; damaged on the server: truncated blob, then one wrong hash
        seq_n2, _ = build_and_publish("2.37-beta23", v3)
        blob = stage / "vcfg" / "beta" / "blobs" / hashlib.sha256(v3["vcfg_classic51.prx"]).hexdigest()
        good = blob.read_bytes()
        blob.write_bytes(good[: len(good) // 2])
        rc = chk(c)
        ra = L.r_apply(str(c).encode(), port, None)
        row("truncated file on the server -> refused, plugins kept", rc == AVAILABLE and ra == -3 and live(c) == v2 and
            not list(c.glob("*.new")), f"apply={RC.get(ra, ra)}")
        bad = bytearray(good)
        bad[-1] ^= 0xFF
        blob.write_bytes(bytes(bad))
        ra = L.r_apply(str(c).encode(), port, None)
        row("one of three files with a wrong hash -> refused, plugins kept", ra == -9 and live(c) == v2,
            f"apply={RC.get(ra, ra)}")
        blob.write_bytes(good)

        # power cut between file 2 and file 3 of the switch, then the next launcher start
        def cut(op, a, b):
            return 1 if op == b"before_rename" and a.endswith(b"vcfg_alt_16.prx.new") else 0
        cb = FS_CB(cut)
        ra = L.r_apply(str(c).encode(), port, ctypes.cast(cb, ctypes.c_void_p).value)
        mid = live(c)
        rr = L.r_recover(str(c).encode())
        row("power cut between file 2 and 3, then recovery -> one whole set",
            ra == -14 and mid["vcfg_alt_16.prx"] is None and live(c) == v3 and rr == 1,
            f"apply={RC.get(ra, ra)} recover={RC.get(1000 + rr, rr)} info={info(c)}")

        # rollback (06 BETA, CIRCLE)
        rbv = ctypes.create_string_buffer(32)
        rb = L.r_rollback(str(c).encode(), rbv)
        rc = chk(c)
        row("rollback -> previous set; the left build offered, not pushed",
            rb == OK and live(c) == v2 and rc == 5, f"rollback={RC.get(rb, rb)} to {rbv.value.decode()} check={RC.get(rc, rc)}")

        # bad build N+3 published, installed on console B; withdraw to N+2
        cb_ = console("B", v0)
        seq_n3, _ = build_and_publish("2.37-beta24", v4)
        rc = chk(cb_)
        ra = L.r_apply(str(cb_).encode(), port, None)
        assert rc == AVAILABLE and ra == OK and live(cb_) == v4, (rc, ra)
        cc = console("C", v0)
        good_m = hist / f"manifest-2.37-beta23-{seq_n2}.json"
        r = run([PY, str(UPD / "publish.py"), "--withdraw-to", str(good_m), "--key", str(priv), "--min-launcher-build",
                 str(B), "--changelog", "Back to 2.37-beta23: 2.37-beta24 withdrawn", "--out", str(stage),
                 "--state-file", str(state)])
        wseq = json.loads((stage / "vcfg" / "beta" / "manifest.json").read_text())["seq"]
        rv = run([PY, str(UPD / "verify_server.py"), "--url", url, "--pubkey-hex", pk0, "--expect-version", "2.37-beta23",
                  "--min-seq", str(seq_n3)])
        rcb = chk(cb_)
        rab = L.r_apply(str(cb_).encode(), port, None) if rcb == AVAILABLE else rcb
        rcc = chk(cc)
        rac = L.r_apply(str(cc).encode(), port, None) if rcc == AVAILABLE else rcc
        row("--withdraw-to: console on the bad build gets the good one back",
            r.returncode == 0 and rv.returncode == 0 and wseq > seq_n3 and rcb == AVAILABLE and rab == OK and live(cb_) == v3,
            f"withdraw seq={wseq} verify rc={rv.returncode} check={RC.get(rcb, rcb)} apply={RC.get(rab, rab)}")
        row("--withdraw-to: a fresh console gets the good build", rcc == AVAILABLE and rac == OK and live(cc) == v3,
            f"check={RC.get(rcc, rcc)}")
        rcb2 = chk(cb_)
        row("after the withdrawal nothing more is offered", rcb2 == NO_UPDATE, f"check={RC.get(rcb2, rcb2)}")
    finally:
        srv.terminate()
        srv.wait(5)
        print(f"[INFO] http.server pid {srv.pid} stopped", flush=True)

    bad = [r for r in ROWS if not r[1]]
    print("\n| step | result |\n|---|---|")
    for s, ok, _ in ROWS:
        print(f"| {s} | {'PASS' if ok else 'FAIL'} |")
    print(f"\nrehearse: {len(ROWS) - len(bad)} PASS, {len(bad)} FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
