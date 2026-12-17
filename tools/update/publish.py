#!/usr/bin/env python3
"""Publish a signed static beta plugin update directory for VCFG.

Produces a static tree ready to upload to any HTTP server (nginx, Caddy, Apache, S3):
  <out>/vcfg/beta/manifest.json
  <out>/vcfg/beta/manifest.sig          (64-byte raw Ed25519 signature over manifest.json)
  <out>/vcfg/beta/blobs/<sha256>        (content-addressed FSELF .prx blobs, deduplicated)

SAFETY REFUSALS (all enforced before writing anything to --out):
  1. Refuses dev builds (VERSION with dev/auto/dirty/test/wip/local, or dev-only markers).
  2. Refuses dirty git working trees (`git status --porcelain` must be empty).
  3. Refuses private key files stored inside a git repo, inside --tree, or inside --out.
  4. Refuses PRX files not listed with matching HEAD commit, VERSION, size, and SHA-256
     in build/build_record.json written by the build scripts (prevents signing stale PRXs).
  5. Verifies PS4 FSELF magic (4f153d1d00010112), non-symlink paths, and size bounds.
  6. Self-verifies manifest.sig against the derived Ed25519 public key before committing.
  7. seq (the launcher installs only FORWARD): default = unix time of the publish, at least 1 above the last
     published seq (--state-file and the manifest already in --out); refuses seq <= last seq and
     seq <= --min-launcher-build (a PKG built at epoch E counts as installed seq E on the console).

WITHDRAW a bad update: --withdraw-to <manifest.json of the last good publish> re-signs that version's files
(blobs must already be in <out>/vcfg/<channel>/blobs) under a NEW, higher seq: consoles on the bad build are
offered the good one again; consoles still on the good one see the same version and are not bothered.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FSELF_MAGIC = bytes.fromhex("4f153d1d00010112")
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
MIN_BLOB = 64
MAX_BLOB = 32 * 1024 * 1024
MAX_MANIFEST = 16384
UINT64_MAX = (1 << 64) - 1

DEV_VERSION_RE = re.compile(r"(^|[-._])(dev\d*|auto\d*|dirty|test\d*|wip|local)($|[-._])", re.IGNORECASE)
SAFE_VERSION_RE = re.compile(r"^[0-9A-Za-z._-]{1,31}$")
DEV_BINARY_MARKERS = (
    b"VCFG_DEV_BUILD",
    b"/data/bb_probe/remote.txt",
    b"remote_pad",
    b"/data/bb_probe/shot_req",
)

FILE_MAP = (
    ("vcfg16.prx", Path("build/vcfg/vcfg.prx")),
    ("vcfg_classic51.prx", Path("build/classic/vcfg_classic.prx")),
    ("vcfg_alt_16.prx", Path("build/classic/vcfg_classic.prx")),
)


def is_subpath(child: Path, parent: Path) -> bool:
    for c, p in (
        (Path(os.path.abspath(str(child))), Path(os.path.abspath(str(parent)))),
        (child.resolve(), parent.resolve()),
    ):
        try:
            c.relative_to(p)
            return True
        except ValueError:
            pass
    return False


def is_inside_git_repo(path: Path) -> bool:
    for start in (Path(os.path.abspath(str(path))), path.resolve()):
        for p in (start, *start.parents):
            if (p / ".git").exists():
                return True
    return False


def _find_openssl() -> str:
    exe = shutil.which("openssl")
    if exe:
        return exe
    for cand in (
        r"C:\Program Files\Git\mingw64\bin\openssl.exe",
        r"C:\Program Files\Git\usr\bin\openssl.exe",
    ):
        if Path(cand).is_file():
            return cand
    raise RuntimeError("Neither Python 'cryptography' nor 'openssl' CLI was found")


def sign_and_verify_ed25519(key_pem_path: Path, message: bytes) -> tuple[bytes, bytes]:
    """Return (sig_64_bytes, raw_pub_32_bytes) after signing AND self-verifying."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        priv = serialization.load_pem_private_key(key_pem_path.read_bytes(), password=None)
        if not isinstance(priv, Ed25519PrivateKey):
            raise RuntimeError("Private key is not an Ed25519 key")
        sig = priv.sign(message)
        pub = priv.public_key()
        pub.verify(sig, message)
        raw_pub = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        assert len(sig) == 64 and len(raw_pub) == 32
        return sig, raw_pub
    except ImportError:
        pass

    openssl = _find_openssl()
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        msg_p = td_p / "manifest.json"
        sig_p = td_p / "manifest.sig"
        pub_p = td_p / "pub.pem"
        pub_der_p = td_p / "pub.der"
        msg_p.write_bytes(message)

        subprocess.run(
            [openssl, "pkey", "-in", str(key_pem_path), "-pubout", "-out", str(pub_p)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [openssl, "pkey", "-in", str(key_pem_path), "-pubout", "-outform", "DER", "-out", str(pub_der_p)],
            check=True,
            capture_output=True,
        )
        der = pub_der_p.read_bytes()
        if len(der) != 44 or not der.startswith(ED25519_SPKI_PREFIX):
            raise RuntimeError("Private key is not an Ed25519 key")
        raw_pub = der[12:]

        subprocess.run(
            [openssl, "pkeyutl", "-sign", "-inkey", str(key_pem_path), "-rawin",
             "-in", str(msg_p), "-out", str(sig_p)],
            check=True,
            capture_output=True,
        )
        sig = sig_p.read_bytes()
        if len(sig) != 64:
            raise RuntimeError(f"Expected 64-byte Ed25519 signature, got {len(sig)}")

        subprocess.run(
            [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_p), "-rawin",
             "-in", str(msg_p), "-sigfile", str(sig_p)],
            check=True,
            capture_output=True,
        )
        return sig, raw_pub


def check_git_clean(tree: Path) -> str:
    rev = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
    )
    if rev.returncode != 0:
        raise RuntimeError(f"Not a valid git worktree: {tree} ({rev.stderr.strip()})")
    st = subprocess.run(
        ["git", "-C", str(tree), "status", "--porcelain"],
        capture_output=True,
        text=True,
    )
    if st.returncode != 0:
        raise RuntimeError(f"git status failed: {st.stderr.strip()}")
    if st.stdout.strip():
        raise RuntimeError(f"Refusing dirty git tree ({tree}):\n{st.stdout.strip()}")
    return rev.stdout.strip()


def validate_changelog(text: str, label: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise RuntimeError(f"{label} must not be empty")
    if len(cleaned.encode("utf-8")) > 155:
        raise RuntimeError(f"{label} exceeds 155 UTF-8 bytes")
    if any(ord(c) < 0x20 for c in cleaned):
        raise RuntimeError(f"{label} must be a single line with no control characters")
    # Launcher TTF fonts cover U+0410..U+044F (А-Я, а-я) without Ё/ё; normalize safely.
    cleaned = cleaned.replace("\u0401", "\u0415").replace("\u0451", "\u0435")
    return cleaned


def load_build_record(tree: Path) -> dict[str, dict]:
    rec_path = tree / "build" / "build_record.json"
    if not rec_path.is_file():
        raise RuntimeError(
            f"Missing build record {rec_path}: rebuild both plugins with build.ps1 and classic/build.ps1 "
            "for the current commit before publishing."
        )
    try:
        doc = json.loads(rec_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Cannot parse build record {rec_path}: {exc}") from exc
    files = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files, dict):
        raise RuntimeError(f"Invalid build record format in {rec_path}")
    return files


def last_published_seq(out_dir: Path, channel: str, state_file: Path | None) -> int:
    """Highest seq seen in the state file and in the manifest already staged in --out (0 = none)."""
    last = 0
    if state_file and Path(state_file).is_file():
        try:
            last = max(last, int(json.loads(Path(state_file).read_text(encoding="utf-8")).get("last_seq", 0) or 0))
        except Exception as exc:
            raise RuntimeError(f"Cannot read state file {state_file}: {exc}") from exc
    mp = Path(out_dir) / "vcfg" / channel / "manifest.json"
    if mp.is_file():
        try:
            last = max(last, int(json.loads(mp.read_text(encoding="utf-8")).get("seq", 0) or 0))
        except Exception as exc:
            raise RuntimeError(f"Cannot read the manifest already in --out ({mp}): {exc}") from exc
    return last


def choose_seq(seq: int | None, last: int, min_launcher_build: int) -> int:
    if seq is None:
        seq = max(int(time.time()), last + 1)
    if seq <= 0 or seq > UINT64_MAX:
        raise RuntimeError(f"seq out of uint64 range (got {seq})")
    if seq <= last:
        raise RuntimeError(f"seq {seq} is not above the last published seq {last}: consoles only move forward")
    if seq <= min_launcher_build:
        raise RuntimeError(f"seq {seq} must be above --min-launcher-build {min_launcher_build} "
                           "(a PKG built at that epoch counts as that seq)")
    return seq


def write_signed(manifest_obj: dict, blobs: dict, key_path: Path, out_dir: Path, channel: str,
                 state_file: Path | None, git_rev: str) -> dict:
    manifest_bytes = (json.dumps(manifest_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST:
        raise RuntimeError(f"Manifest too large ({len(manifest_bytes)} > {MAX_MANIFEST} bytes)")

    sig_bytes, raw_pub = sign_and_verify_ed25519(key_path, manifest_bytes)

    chan_dir = out_dir / "vcfg" / channel
    blobs_dir = chan_dir / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)

    # Write blobs first (content-addressed, immutable), then manifest + sig atomically.
    for sha, data in blobs.items():
        bp = blobs_dir / sha
        if not bp.is_file() or hashlib.sha256(bp.read_bytes()).hexdigest() != sha:
            tmp = blobs_dir / f"{sha}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, bp)

    m_tmp = chan_dir / "manifest.json.tmp"
    s_tmp = chan_dir / "manifest.sig.tmp"
    m_tmp.write_bytes(manifest_bytes)
    s_tmp.write_bytes(sig_bytes)
    os.replace(m_tmp, chan_dir / "manifest.json")
    os.replace(s_tmp, chan_dir / "manifest.sig")

    version = manifest_obj["version"]
    seq = manifest_obj["seq"]
    if state_file:
        state_file = state_file.resolve()
        state_file.parent.mkdir(parents=True, exist_ok=True)
        st_obj = {
            "version": version,
            "channel": channel,
            "git_rev": git_rev,
            "pubkey_hex": raw_pub.hex(),
            "published_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "last_seq": seq,
        }
        st_tmp = state_file.with_suffix(state_file.suffix + ".tmp")
        st_tmp.write_bytes((json.dumps(st_obj, indent=2) + "\n").encode("utf-8"))
        os.replace(st_tmp, state_file)

    return {
        "version": version,
        "seq": seq,
        "git_rev": git_rev,
        "pubkey_hex": raw_pub.hex(),
        "pubkey_sha256": hashlib.sha256(raw_pub).hexdigest(),
        "manifest_path": str(chan_dir / "manifest.json"),
        "sig_path": str(chan_dir / "manifest.sig"),
        "unique_blobs": len(blobs),
        "download_bytes": sum(len(d) for d in blobs.values()),
    }


def withdraw(
    good_manifest: Path,
    key_path: Path,
    min_launcher_build: int,
    changelog_en: str,
    changelog_ru: str | None,
    out_dir: Path,
    channel: str = "beta",
    seq: int | None = None,
    state_file: Path | None = None,
) -> dict:
    """Re-publish the files of an earlier good manifest under a new, higher seq (withdraws the current build)."""
    key_raw, out_raw = key_path, out_dir
    key_path = key_path.resolve()
    out_dir = out_dir.resolve()
    if channel != "beta":
        raise RuntimeError(f"Unsupported channel '{channel}' (only 'beta' is supported)")
    if min_launcher_build <= 0 or min_launcher_build > UINT64_MAX:
        raise RuntimeError(f"min_launcher_build out of uint64 range (got {min_launcher_build})")
    if not key_path.is_file():
        raise RuntimeError(f"Private key file not found: {key_path}")
    if is_inside_git_repo(key_raw) or is_subpath(key_raw, out_raw):
        raise RuntimeError(f"Refusing private key stored inside a git repository or the output directory: {key_path}")
    try:
        good = json.loads(Path(good_manifest).read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Cannot read the good manifest {good_manifest}: {exc}") from exc
    version = str(good.get("version", ""))
    if good.get("schema") != "vcfg-update-v1" or good.get("channel") != channel or not SAFE_VERSION_RE.fullmatch(version):
        raise RuntimeError(f"{good_manifest} is not a {channel} vcfg-update-v1 manifest")
    if DEV_VERSION_RE.search(version):
        raise RuntimeError(f"Refusing dev/auto/test VERSION={version!r} for public channel '{channel}'")
    files = good.get("files")
    names = [f.get("name") for f in files] if isinstance(files, list) else []
    if sorted(names) != sorted(n for n, _ in FILE_MAP):
        raise RuntimeError(f"{good_manifest}: files must be exactly {[n for n, _ in FILE_MAP]}")
    blobs_dir = out_dir / "vcfg" / channel / "blobs"
    blobs: dict = {}
    entries = []
    for f in files:
        sha = str(f.get("sha256", "")).lower()
        bp = blobs_dir / sha
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or not bp.is_file():
            raise RuntimeError(f"Blob {sha[:12]} of {f.get('name')} is not in {blobs_dir}: the good build must "
                               "still be on the server (blobs are never deleted)")
        data = bp.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha or len(data) != f.get("size") or not data.startswith(FSELF_MAGIC):
            raise RuntimeError(f"Blob {sha[:12]} does not match the good manifest (hash/size/FSELF)")
        blobs[sha] = data
        entries.append({"name": f["name"], "size": len(data), "sha256": sha})
    seq = choose_seq(seq, last_published_seq(out_dir, channel, state_file), min_launcher_build)
    cl_en = validate_changelog(changelog_en, "--changelog")
    cl_ru = validate_changelog(changelog_ru if changelog_ru else cl_en, "--changelog-ru")
    manifest_obj = {
        "schema": "vcfg-update-v1",
        "channel": channel,
        "version": version,
        "seq": seq,
        "min_launcher_build": min_launcher_build,
        "changelog_en": cl_en,
        "changelog_ru": cl_ru,
        "files": entries,
    }
    return write_signed(manifest_obj, blobs, key_path, out_dir, channel, state_file, "withdraw")


def publish(
    tree: Path,
    key_path: Path,
    min_launcher_build: int,
    changelog_en: str,
    changelog_ru: str | None,
    out_dir: Path,
    channel: str = "beta",
    seq: int | None = None,
    state_file: Path | None = None,
) -> dict:
    tree_raw = tree
    key_raw = key_path
    out_raw = out_dir
    tree = tree.resolve()
    key_path = key_path.resolve()
    out_dir = out_dir.resolve()

    if channel != "beta":
        raise RuntimeError(f"Unsupported channel '{channel}' (only 'beta' is supported)")
    if min_launcher_build <= 0 or min_launcher_build > UINT64_MAX:
        raise RuntimeError(f"min_launcher_build out of uint64 range (got {min_launcher_build})")
    if not key_path.is_file():
        raise RuntimeError(f"Private key file not found: {key_path}")
    if is_inside_git_repo(key_raw) or is_subpath(key_raw, tree_raw):
        raise RuntimeError(f"Refusing private key stored inside a git repository / tree: {key_path}")
    if is_subpath(key_raw, out_raw):
        raise RuntimeError(f"Refusing private key stored inside the output directory ({out_dir}): {key_path}")

    git_rev = check_git_clean(tree)

    ver_file = tree / "VERSION"
    if not ver_file.is_file():
        raise RuntimeError(f"VERSION file missing in {tree}")
    version = ver_file.read_text(encoding="utf-8").splitlines()[0].strip()
    if not SAFE_VERSION_RE.fullmatch(version):
        raise RuntimeError(f"Invalid VERSION string: {version!r}")
    if DEV_VERSION_RE.search(version):
        raise RuntimeError(f"Refusing dev/auto/test build VERSION={version!r} for public channel '{channel}'")

    cl_en = validate_changelog(changelog_en, "--changelog")
    cl_ru = validate_changelog(changelog_ru if changelog_ru else cl_en, "--changelog-ru")

    build_files = load_build_record(tree)
    build_dir = (tree / "build").resolve()

    blobs: dict[str, bytes] = {}
    file_entries: list[dict] = []
    for target_name, rel_src in FILE_MAP:
        rel_key = rel_src.as_posix()
        src = tree / rel_src
        if src.is_symlink():
            raise RuntimeError(f"Refusing symlink PRX: {src}")
        if not src.is_file():
            raise RuntimeError(f"Built plugin missing: {src}")
        if not is_subpath(src, build_dir):
            raise RuntimeError(f"Refusing PRX outside build/: {src}")

        rec = build_files.get(rel_key)
        if not isinstance(rec, dict):
            raise RuntimeError(
                f"PRX {rel_key} is not listed in build/build_record.json: rebuild for commit {git_rev[:10]}"
            )
        if rec.get("git_rev") != git_rev:
            raise RuntimeError(
                f"Stale PRX {rel_key}: build_record.json is for commit {str(rec.get('git_rev', '?'))[:10]}, "
                f"current HEAD is {git_rev[:10]}"
            )
        if rec.get("dirty", False):
            raise RuntimeError(
                f"PRX {rel_key} was built from a tree with uncommitted changes (build_record.json dirty=true): "
                "commit, rebuild, publish"
            )
        if rec.get("version") != version:
            raise RuntimeError(
                f"Stale PRX {rel_key}: build_record.json is for VERSION={rec.get('version')!r}, "
                f"tree VERSION is {version!r}"
            )

        data = src.read_bytes()
        if len(data) < MIN_BLOB or len(data) > MAX_BLOB:
            raise RuntimeError(f"Plugin size out of range for {src}: {len(data)} bytes")
        if not data.startswith(FSELF_MAGIC):
            raise RuntimeError(
                f"FSELF magic check failed for {src}: got {data[:8].hex()}, expected {FSELF_MAGIC.hex()}"
            )
        for marker in DEV_BINARY_MARKERS:
            if marker in data:
                raise RuntimeError(f"Refusing dev-instrumented binary {src} (contains marker {marker!r})")
        sha = hashlib.sha256(data).hexdigest()
        if rec.get("sha256") != sha or rec.get("size") != len(data):
            raise RuntimeError(
                f"Stale/modified PRX {rel_key}: sha256/size does not match build/build_record.json "
                f"(disk={sha[:12]}:{len(data)}, record={str(rec.get('sha256', '?'))[:12]}:{rec.get('size')})"
            )
        blobs[sha] = data
        file_entries.append({"name": target_name, "size": len(data), "sha256": sha})

    seq = choose_seq(seq, last_published_seq(out_dir, channel, state_file), min_launcher_build)
    manifest_obj: dict = {
        "schema": "vcfg-update-v1",
        "channel": channel,
        "version": version,
        "seq": seq,
        "min_launcher_build": min_launcher_build,
        "changelog_en": cl_en,
        "changelog_ru": cl_ru,
        "files": file_entries,
    }
    return write_signed(manifest_obj, blobs, key_path, out_dir, channel, state_file, git_rev)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Publish a signed static VCFG beta update directory")
    ap.add_argument("--tree", default="", help="Clean built git worktree (contains build/build_record.json)")
    ap.add_argument("--withdraw-to", default="",
                    help="manifest.json of the last GOOD publish: re-sign its files under a new seq (withdraw)")
    ap.add_argument("--key", required=True, help="Path to Ed25519 private key PEM (outside repo and --out)")
    ap.add_argument("--min-launcher-build", required=True, type=int, help="Minimum VCFG_BUILD_EPOCH required")
    ap.add_argument("--changelog", required=True, help="Single-line English changelog")
    ap.add_argument("--changelog-ru", default="", help="Optional single-line Russian changelog")
    ap.add_argument("--out", required=True, help="Output directory to stage static files for upload")
    ap.add_argument("--channel", default="beta", help="Update channel (default: beta)")
    ap.add_argument("--seq", type=int, default=None,
                    help="Publish sequence (default: unix time, at least last seq + 1); consoles install only a higher seq")
    ap.add_argument("--state-file", default="", help="Optional publish log JSON")
    args = ap.parse_args(argv)

    if bool(args.tree) == bool(args.withdraw_to):
        print("PUBLISH REFUSED: give exactly one of --tree (new build) or --withdraw-to (withdraw)", file=sys.stderr)
        return 1
    common = dict(
        key_path=Path(args.key),
        min_launcher_build=args.min_launcher_build,
        changelog_en=args.changelog,
        changelog_ru=args.changelog_ru or None,
        out_dir=Path(args.out),
        channel=args.channel,
        seq=args.seq,
        state_file=Path(args.state_file) if args.state_file else None,
    )
    try:
        if args.withdraw_to:
            res = withdraw(good_manifest=Path(args.withdraw_to), **common)
        else:
            res = publish(tree=Path(args.tree), **common)
    except Exception as exc:
        print(f"PUBLISH REFUSED: {exc}", file=sys.stderr)
        return 1

    mb = res["download_bytes"] / (1024 * 1024)
    print(f"[PUBLISH OK] version={res['version']} seq={res['seq']} git={res['git_rev'][:10]}")
    print(f"             pubkey={res['pubkey_hex']}")
    print(f"             pubkey_sha256={res['pubkey_sha256']}")
    print(f"             blobs={res['unique_blobs']} unique ({mb:.2f} MB download)")
    print(f"             manifest={res['manifest_path']}")
    print(f"             sig={res['sig_path']}")
    out_b = Path(args.out).resolve() / "vcfg" / args.channel
    print("Upload: blobs first, then both manifest files swapped together:")
    print(f"  scp -r {out_b / 'blobs'} <user>@<HOST>:/var/www/vcfg/{args.channel}/")
    print(f"  scp {out_b / 'manifest.json'} <user>@<HOST>:/var/www/vcfg/{args.channel}/manifest.json.tmp")
    print(f"  scp {out_b / 'manifest.sig'} <user>@<HOST>:/var/www/vcfg/{args.channel}/manifest.sig.tmp")
    print(f'  ssh <user>@<HOST> "cd /var/www/vcfg/{args.channel} && mv manifest.sig.tmp manifest.sig && mv manifest.json.tmp manifest.json"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
