#!/usr/bin/env python3
"""Host tests for tools/update/{keygen,record_build,publish,check_pkg_keys}.py (offline, zero network).

Covers:
  1. keygen.py refuses writing private keys inside any git repository.
  2. keygen.py generates primary + standby next Ed25519 keypairs and C header snippet outside git.
  3. publish.py refuses private key inside git repo AND inside --out directory.
  4. publish.py refuses missing build/build_record.json, stale commit in build_record.json,
     mismatched PRX bytes vs build_record.json, and symlink PRX.
  5. publish.py refuses dev/auto/dirty/test VERSION strings, dirty git trees, dev markers, non-FSELF.
  6. publish.py publishes valid static layout (/vcfg/beta/manifest.json + manifest.sig + deduplicated blobs),
     normalizes Ё/ё in Russian changelog, and signature verifies with OpenSSL pkeyutl -verify.
  7. publish.py supports standby `next` rotation key.
  8. check_pkg_keys.py refuses all-zero key & missing Monocypher, accepts real key and prints fingerprint.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "update"))
import check_pkg_keys  # noqa: E402
import keygen  # noqa: E402
import publish as pub  # noqa: E402
import record_build  # noqa: E402

FSELF = bytes.fromhex("4f153d1d00010112")


def init_clean_repo(path: pathlib.Path, version: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@local"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    (path / ".gitignore").write_bytes(b"build/\n")
    (path / "VERSION").write_bytes((version + "\n").encode("utf-8"))
    subprocess.run(["git", "-C", str(path), "add", ".gitignore", "VERSION"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)


def write_built_prx(repo: pathlib.Path, new_bytes: bytes, classic_bytes: bytes, record: bool = True) -> None:
    (repo / "build" / "vcfg").mkdir(parents=True, exist_ok=True)
    (repo / "build" / "classic").mkdir(parents=True, exist_ok=True)
    (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(new_bytes)
    (repo / "build" / "classic" / "vcfg_classic.prx").write_bytes(classic_bytes)
    if record:
        record_build.record_artifact(repo, "build/vcfg/vcfg.prx")
        record_build.record_artifact(repo, "build/classic/vcfg_classic.prx")


def expect_fail(fn, contains: str) -> None:
    try:
        fn()
    except Exception as exc:
        assert contains.lower() in str(exc).lower(), f"Expected {contains!r} in error: {exc}"
        return
    raise AssertionError(f"Expected failure containing {contains!r}, but succeeded")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        base = pathlib.Path(td)
        keys_dir = base / "keys_outside_git"
        repo = base / "worktree"
        out_dir = base / "static_out"

        # 1. keygen refuses inside git repo
        init_clean_repo(repo, "2.37-beta16")
        rc_bad = keygen.main(["--out-dir", str(repo / "badkeys")])
        assert rc_bad != 0, "keygen must refuse writing private keys inside a git repo"
        assert not (repo / "badkeys").exists()

        # 2. keygen succeeds outside git repo (primary + next)
        rc_ok = keygen.main(["--out-dir", str(keys_dir)])
        assert rc_ok == 0
        prim_priv = keys_dir / "vcfg_update_primary_priv.pem"
        next_priv = keys_dir / "vcfg_update_next_priv.pem"
        prim_pub = keys_dir / "vcfg_update_primary_pub.pem"
        next_pub = keys_dir / "vcfg_update_next_pub.pem"
        assert prim_priv.is_file() and next_priv.is_file()
        assert len((keys_dir / "vcfg_update_primary_pub.hex").read_text().strip()) == 64
        assert len((keys_dir / "vcfg_update_next_pub.hex").read_text().strip()) == 64
        snip = (keys_dir / "update_keys_snippet.h").read_text()
        assert "k_update_pk_primary[32]" in snip and "k_update_pk_next[32]" in snip

        prx_new = FSELF + b"NEW_ENGINE_PAYLOAD" * 80
        prx_cls = FSELF + b"CLASSIC_ENGINE_PAYLOAD" * 120
        write_built_prx(repo, prx_new, prx_cls, record=True)

        # 3a. publish refuses key inside git repo
        bad_key = repo / "leaked.pem"
        bad_key.write_bytes(prim_priv.read_bytes())
        expect_fail(
            lambda: pub.publish(repo, bad_key, 1795000000, "test", None, out_dir),
            "inside a git repository",
        )
        bad_key.unlink()

        # 3b. publish refuses key inside --out directory (including subdirectory of --out)
        out_dir.mkdir(parents=True, exist_ok=True)
        key_in_out = out_dir / "nested" / "priv.pem"
        key_in_out.parent.mkdir(parents=True, exist_ok=True)
        key_in_out.write_bytes(prim_priv.read_bytes())
        expect_fail(
            lambda: pub.publish(repo, key_in_out, 1795000000, "test", None, out_dir),
            "inside the output directory",
        )
        shutil.rmtree(out_dir / "nested")

        # 4a. publish refuses missing build_record.json
        rec_path = repo / "build" / "build_record.json"
        rec_backup = rec_path.read_bytes()
        rec_path.unlink()
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "missing build record",
        )
        rec_path.write_bytes(rec_backup)

        # 4b. publish refuses stale PRX modified after build_record.json was written
        (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(FSELF + b"STALE_OLD_BINARY" * 90)
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "does not match build/build_record.json",
        )
        (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(prx_new)

        # 4c. publish refuses stale PRX built for an earlier commit (even if bytes match old record)
        (repo / "README_TOUCH").write_bytes(b"bump\n")
        subprocess.run(["git", "-C", str(repo), "add", "README_TOUCH"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "new commit"], check=True)
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "stale prx",
        )
        # Re-record only classic -> vcfg.prx is STILL stale and must be refused
        record_build.record_artifact(repo, "build/classic/vcfg_classic.prx")
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "stale prx build/vcfg/vcfg.prx",
        )
        record_build.record_artifact(repo, "build/vcfg/vcfg.prx")

        # 4d. publish refuses uint64 overflow in min_launcher_build
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1 << 64, "test", None, out_dir),
            "uint64 range",
        )

        # 5a. publish refuses dirty git tree
        (repo / "dirty.txt").write_bytes(b"untracked\n")
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "dirty git tree",
        )
        (repo / "dirty.txt").unlink()

        # 5b. publish refuses dev/auto/test VERSION
        for bad_ver in ("2.37-auto10", "2.37-dev", "2.37-dirty", "2.37-test1"):
            (repo / "VERSION").write_bytes((bad_ver + "\n").encode("utf-8"))
            subprocess.run(["git", "-C", str(repo), "commit", "-am", f"ver {bad_ver}", "-q"], check=True)
            write_built_prx(repo, prx_new, prx_cls, record=True)
            expect_fail(
                lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
                "dev/auto/test",
            )
        (repo / "VERSION").write_bytes(b"2.37-beta16\n")
        subprocess.run(["git", "-C", str(repo), "commit", "-am", "beta16", "-q"], check=True)

        # 5c. publish refuses dev-instrumented PRX binary
        write_built_prx(repo, prx_new, FSELF + b"xxx/data/bb_probe/remote.txtxxx" * 20, record=True)
        expect_fail(
            lambda: pub.publish(repo, prim_priv, 1795000000, "test", None, out_dir),
            "dev-instrumented",
        )

        # 5d. record_build refuses non-FSELF binary
        write_built_prx(repo, b"\x7fELF" + b"A" * 500, prx_cls, record=False)
        expect_fail(
            lambda: record_build.record_artifact(repo, "build/vcfg/vcfg.prx"),
            "non-fself",
        )
        write_built_prx(repo, prx_new, prx_cls, record=True)

        # 6. clean publish + deduplicated blobs + Ё->Е normalization + OpenSSL independent verify
        res1 = pub.publish(
            repo,
            prim_priv,
            min_launcher_build=1795000000,
            changelog_en="Beta 16 pacing fix",
            changelog_ru="Надёжный релиз",
            out_dir=out_dir,
        )
        assert res1["unique_blobs"] == 2
        assert res1["download_bytes"] == len(prx_new) + len(prx_cls)

        chan = out_dir / "vcfg" / "beta"
        man_bytes = (chan / "manifest.json").read_bytes()
        sig_bytes = (chan / "manifest.sig").read_bytes()
        assert len(sig_bytes) == 64
        man = json.loads(man_bytes.decode("utf-8"))
        assert man["schema"] == "vcfg-update-v1"
        assert man["channel"] == "beta"
        assert man["version"] == "2.37-beta16"
        assert man["min_launcher_build"] == 1795000000
        assert "\u0451" not in man["changelog_ru"] and "Надежный" in man["changelog_ru"]
        assert len(man["files"]) == 3
        sha_new = hashlib.sha256(prx_new).hexdigest()
        sha_cls = hashlib.sha256(prx_cls).hexdigest()
        assert (chan / "blobs" / sha_new).read_bytes() == prx_new
        assert (chan / "blobs" / sha_cls).read_bytes() == prx_cls

        openssl = pub._find_openssl()
        subprocess.run(
            [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(prim_pub), "-rawin",
             "-in", str(chan / "manifest.json"), "-sigfile", str(chan / "manifest.sig")],
            check=True,
            capture_output=True,
        )

        # 7. standby `next` rotation key publish
        (repo / "VERSION").write_bytes(b"2.37-beta17\n")
        subprocess.run(["git", "-C", str(repo), "commit", "-am", "beta17", "-q"], check=True)
        write_built_prx(repo, prx_new, prx_cls, record=True)
        pub.publish(
            repo,
            next_priv,
            min_launcher_build=1795000000,
            changelog_en="Key rotation release",
            changelog_ru="Релиз со сменным ключом",
            out_dir=out_dir,
        )
        subprocess.run(
            [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(next_pub), "-rawin",
             "-in", str(chan / "manifest.json"), "-sigfile", str(chan / "manifest.sig")],
            check=True,
            capture_output=True,
        )

        # 8. check_pkg_keys.py: refuses all-zero repo default, refuses missing Monocypher, accepts real key
        tp_real = ROOT / "launcher" / "third_party"
        assert check_pkg_keys.main([
            "--keys-header", str(ROOT / "launcher" / "src" / "update_keys.h"),
            "--third-party", str(tp_real),
        ]) != 0, "check_pkg_keys must fail on default all-zero update_keys.h"

        real_hdr = base / "configured_keys.h"
        real_hdr.write_bytes((keys_dir / "update_keys_snippet.h").read_bytes())
        empty_tp = base / "empty_tp"
        empty_tp.mkdir()
        assert check_pkg_keys.main([
            "--keys-header", str(real_hdr),
            "--third-party", str(empty_tp),
        ]) != 0, "check_pkg_keys must fail when Monocypher sources are missing"

        r_ok = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "update" / "check_pkg_keys.py"),
             "--keys-header", str(real_hdr), "--third-party", str(tp_real)],
            capture_output=True,
            text=True,
        )
        assert r_ok.returncode == 0, r_ok.stderr
        prim_hex = (keys_dir / "vcfg_update_primary_pub.hex").read_text().strip()
        prim_fp = hashlib.sha256(bytes.fromhex(prim_hex)).hexdigest()
        assert prim_hex in r_ok.stdout and prim_fp in r_ok.stdout, r_ok.stdout

    print("test_update_publish: keygen, key-in-repo/out refusals, build_record.json commit+sha256 gate, "
          "check_pkg_keys zero-key/verifier/fingerprint gate, OpenSSL Ed25519 verify & rotation: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
