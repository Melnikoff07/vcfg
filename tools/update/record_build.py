#!/usr/bin/env python3
"""Record a built release PRX into build/build_record.json for the current commit.

Called automatically at the end of build.ps1, classic/build.ps1, and classic/build.sh.
tools/update/publish.py refuses to sign any PRX that is not listed with matching
git_rev (HEAD), VERSION, size, and SHA-256 in build/build_record.json so stale PRX
files sitting in the gitignored build/ directory can never be signed by accident.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys

FSELF_MAGIC = bytes.fromhex("4f153d1d00010112")


def record_artifact(tree: pathlib.Path, rel_path: str) -> dict:
    tree = tree.resolve()
    rel = pathlib.PurePosixPath(rel_path.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts:
        raise RuntimeError(f"Invalid relative artifact path: {rel_path!r}")
    art = tree / pathlib.Path(*rel.parts)
    if art.is_symlink():
        raise RuntimeError(f"Refusing symlink artifact: {art}")
    if not art.is_file():
        raise RuntimeError(f"Built artifact missing: {art}")
    build_dir = (tree / "build").resolve()
    try:
        art.resolve().relative_to(build_dir)
    except ValueError as exc:
        raise RuntimeError(f"Artifact must reside under build/: {art}") from exc

    rev = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
    )
    if rev.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed in {tree}: {rev.stderr.strip()}")
    git_rev = rev.stdout.strip()
    # tracked sources changed since HEAD = the binary is not HEAD's; publish.py refuses such a record (audit M1b)
    st = subprocess.run(
        ["git", "-C", str(tree), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
    )
    dirty = st.returncode != 0 or bool(st.stdout.strip())

    ver_file = tree / "VERSION"
    if not ver_file.is_file():
        raise RuntimeError(f"VERSION missing in {tree}")
    version = ver_file.read_text(encoding="utf-8").splitlines()[0].strip()

    data = art.read_bytes()
    if not data.startswith(FSELF_MAGIC):
        raise RuntimeError(f"Refusing non-FSELF artifact: {art}")
    sha = hashlib.sha256(data).hexdigest()

    rec_path = tree / "build" / "build_record.json"
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict = {"schema": "vcfg-build-record-v1", "files": {}}
    if rec_path.is_file():
        try:
            loaded = json.loads(rec_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
                doc["files"] = dict(loaded["files"])
        except Exception:
            pass

    entry = {
        "git_rev": git_rev,
        "version": version,
        "size": len(data),
        "sha256": sha,
        "dirty": dirty,
    }
    doc["files"][rel.as_posix()] = entry
    tmp = rec_path.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    os.replace(tmp, rec_path)
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record built PRX hash + commit in build/build_record.json")
    ap.add_argument("artifact", help="Relative path under build/ (e.g. build/vcfg/vcfg.prx)")
    ap.add_argument("--tree", default="", help="Repo root (defaults to parent of tools/update)")
    args = ap.parse_args(argv)
    tree = pathlib.Path(args.tree).resolve() if args.tree else pathlib.Path(__file__).resolve().parents[2]
    try:
        e = record_artifact(tree, args.artifact)
    except Exception as exc:
        print(f"BUILD RECORD ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"[BUILD RECORD] {args.artifact} git={e['git_rev'][:10]} ver={e['version']} sha256={e['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
